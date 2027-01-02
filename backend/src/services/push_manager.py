import asyncio
import json
import logging
import re
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

from pywebpush import webpush, WebPushException

from src.utils.config import (
    VAPID_PUBLIC_KEY,
    VAPID_PRIVATE_KEY,
    VAPID_CLAIMS_EMAIL,
)
from src.utils.alert_matching import (
    matches_alert_scope,
    build_alert_notify_key,
    format_push_body,
    ALLOWED_SCOPES,
    clamp_radius_km,
)
from src.utils.kfar_kama import collect_broadcast_track_ids
from src.utils.outbound_policy import skip_outbound_event

logger = logging.getLogger("IronSightPush")

MAX_LAST_NOTIFIED_ENTRIES = 300  # a merged event stores one entry per alert
PUSH_TTL_SECONDS = 120  # the push host keeps the message this long for an unreachable phone
PUSH_TIMEOUT_SECONDS = 10
PUSH_HEADERS = {"Urgency": "high"}  # wake a phone that is in battery saving
PUSH_CONCURRENCY = 10
PUSH_DB_TIMEOUT_SECONDS = 5
_SPAWN_BATCH = 50

# Own threads: the default pool has only a few on a small server, and DNS lookups share it.
_PUSH_EXECUTOR = ThreadPoolExecutor(max_workers=PUSH_CONCURRENCY, thread_name_prefix="push")


def _send_webpush_sync(subscription_info, payload):
    webpush(
        subscription_info=subscription_info,
        data=payload,
        vapid_private_key=VAPID_PRIVATE_KEY,
        # New dict per send: webpush() writes the push host ("aud") into it.
        vapid_claims={"sub": VAPID_CLAIMS_EMAIL},
        ttl=PUSH_TTL_SECONDS,
        timeout=PUSH_TIMEOUT_SECONDS,
        headers=dict(PUSH_HEADERS),
    )


def _push_host(sub):
    """Host name for logs. The full endpoint is a secret URL."""
    try:
        return urlparse(sub["endpoint"]).hostname or "unknown"
    except Exception:
        return "unknown"


def _describe_error(ex):
    """Error text for logs. Exception texts can hold the endpoint, so they are not used."""
    response = getattr(ex, "response", None)
    if response is None:
        return type(ex).__name__
    body = " ".join(str(getattr(response, "text", "") or "").split())
    body = re.sub(r"https?://\S+|[\w\-:]{30,}", "...", body)[:200]
    return f"{type(ex).__name__} status={getattr(response, 'status_code', None)} {body}".rstrip()


def _prune_last_notified(last_notified, active_alert_ids):
    if not last_notified:
        return {}
    pruned = {k: v for k, v in last_notified.items() if k in active_alert_ids}
    if len(pruned) > MAX_LAST_NOTIFIED_ENTRIES:
        keys = list(pruned.keys())[-MAX_LAST_NOTIFIED_ENTRIES:]
        pruned = {k: pruned[k] for k in keys}
    return pruned


def _notified_count(value):
    """City count from a stored "<id>:<count>" key."""
    try:
        return int(str(value).rsplit(":", 1)[-1])
    except ValueError:
        return 0


def _event_members(event, active_events):
    """{alert id: that alert's own towns} for a broadcast event, merged or single."""
    members = {}
    for mid in event.get("merged_ids") or []:
        ev = (active_events or {}).get(mid)
        if ev:
            members[mid] = {
                "id": mid,
                "category": event.get("category"),
                "all_cities": ev["data"].get("all_cities", []),
                "restored": ev.get("restored", False),
            }
    return members or {event.get("id", ""): event}


def _has_news_for(sub, members, last):
    """True if the event is new to this subscriber, or an alert in their scope is new or grew."""
    if not any(mid in last or m.get("restored") for mid, m in members.items()):
        return True
    return any(
        not m.get("restored") and
        (mid not in last or _notified_count(last[mid]) < len(m.get("all_cities") or []))
        and matches_alert_scope(
            sub.get("location"), m, sub.get("scope", "all"), sub.get("radius_km", 10)
        )
        for mid, m in members.items()
    )


class PushManager:
    def __init__(self, db_manager):
        self.db = db_manager
        self._vapid_ready = bool(VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY)
        self._send_sem = asyncio.Semaphore(PUSH_CONCURRENCY)
        # Fan-outs can overlap. One lock per subscriber makes the later one wait for the
        # earlier send to that subscriber only, and then decide on its real result.
        self._sub_locks = {}
        self._notified = {}  # endpoint -> last_notified; newer than a list read earlier
        self._running_ids = []  # alert ids of each running fan-out
        self._latest_ids = set()  # alert ids of the newest broadcast

    def is_configured(self):
        return self._vapid_ready and self.db is not None and self.db.db is not None

    def get_vapid_public_key(self):
        return VAPID_PUBLIC_KEY

    async def upsert_subscription(self, body):
        if not self.is_configured():
            return False, "Push service unavailable", None
        sub = body.get("subscription") or {}
        endpoint = sub.get("endpoint")
        keys = sub.get("keys") or {}
        if not endpoint or not keys.get("p256dh") or not keys.get("auth"):
            return False, "Invalid subscription", None

        scope = body.get("scope", "all")
        if scope not in ALLOWED_SCOPES:
            return False, "Invalid scope", None

        radius_km = clamp_radius_km(body.get("radius_km", 10))

        loc = body.get("location")
        location = None
        if loc and loc.get("lat") is not None and loc.get("lng") is not None:
            location = [float(loc["lat"]), float(loc["lng"])]

        existing = await self.db.get_push_subscription(endpoint)
        client_token = (existing or {}).get("client_token") or secrets.token_urlsafe(32)

        doc = {
            "endpoint": endpoint,
            "keys": {"p256dh": keys["p256dh"], "auth": keys["auth"]},
            "scope": scope,
            "radius_km": radius_km,
            "location": location,
            "client_token": client_token,
            "last_notified": (existing or {}).get("last_notified") or {},
        }
        await self.db.upsert_push_subscription(doc)
        return True, None, client_token

    async def update_location(self, endpoint, lat, lng, client_token):
        if self.db is None or self.db.db is None:
            return "unavailable"
        if not await self.db.verify_push_client(endpoint, client_token):
            return "unauthorized"
        matched = await self.db.update_push_location(endpoint, float(lat), float(lng))
        if not matched:
            return "not_found"
        return "ok"

    async def delete_subscription(self, endpoint, client_token):
        if self.db is None or self.db.db is None:
            return False
        if not await self.db.verify_push_client(endpoint, client_token):
            return False
        self._notified.pop(endpoint, None)
        return await self.db.delete_push_subscription(endpoint)

    async def _send_one(self, subscription_info, payload):
        async with self._send_sem:
            await asyncio.get_running_loop().run_in_executor(
                _PUSH_EXECUTOR, _send_webpush_sync, subscription_info, payload
            )

    @staticmethod
    def _build_messages(events, active_events):
        """(event, its alerts, payload) for each event that may be pushed."""
        messages = []
        for event in events:
            if skip_outbound_event(event) or event.get("category") == "newsFlash":
                continue
            try:
                payload = json.dumps(
                    {
                        "title": f"IRON SIGHT — {event.get('title', 'Alert')}",
                        "body": format_push_body(event),
                        "alertId": event.get("id", ""),
                        "url": "/",
                    },
                    ensure_ascii=False,
                )
                messages.append((event, _event_members(event, active_events), payload))
            except Exception as ex:
                logger.error(f"PUSH_EVENT_SKIPPED: {event.get('id')} {ex}", exc_info=True)
        return messages

    async def notify_matching_subscriptions(self, events, active_events=None):
        """Send each event to every matching subscriber. Safe to call while another call runs."""
        if not self.is_configured() or not events:
            return

        # Before the first await, so that overlapping calls see each other.
        alert_ids = collect_broadcast_track_ids(events)
        messages = self._build_messages(events, active_events)
        self._latest_ids = alert_ids
        if not messages:
            return
        self._running_ids.append(alert_ids)

        started = time.monotonic()
        stats = {"sent": 0, "failed": 0, "removed": 0}
        subs = []
        try:
            subs = await self.db.list_push_subscriptions()
            async with asyncio.TaskGroup() as group:
                for i, sub in enumerate(subs, 1):
                    group.create_task(self._notify_subscriber(sub, messages, stats))
                    if i % _SPAWN_BATCH == 0:
                        await asyncio.sleep(0)  # let polling run between batches
        finally:
            self._running_ids.remove(alert_ids)
            if not self._running_ids:
                self._sub_locks.clear()
            logger.info(
                f"PUSH_FANOUT: events={len(messages)} subscribers={len(subs)} "
                f"sent={stats['sent']} failed={stats['failed']} removed={stats['removed']} "
                f"duration={time.monotonic() - started:.1f}s"
            )

    async def _notify_subscriber(self, sub, messages, stats):
        """Send all messages for one subscriber. Errors stay inside this subscriber."""
        try:
            endpoint = sub["endpoint"]
            lock = self._sub_locks.setdefault(endpoint, asyncio.Lock())
            async with lock:
                last = {**(sub.get("last_notified") or {}), **self._notified.get(endpoint, {})}
                sent_any = False
                for event, members, payload in messages:
                    result = await self._notify_event(sub, event, members, payload, last)
                    if result is None:
                        continue
                    stats[result] += 1
                    if result == "removed":
                        return
                    if result == "sent":
                        sent_any = True
                        for m in members.values():
                            last[m.get("id", "")] = build_alert_notify_key(m)
                        # Keep what every running fan-out may still ask about, not only this one.
                        keep = self._latest_ids.union(*self._running_ids)
                        last = _prune_last_notified(last, keep)
                        self._notified[endpoint] = last
                if sent_any:
                    await self._save_last_notified(sub, last)
        except Exception as ex:
            stats["failed"] += 1
            logger.warning(f"PUSH_SUB_FAIL: host={_push_host(sub)} {_describe_error(ex)}")

    async def _notify_event(self, sub, event, members, payload, last):
        """Returns "sent", "failed", "removed", or None when there is nothing to send."""
        try:
            if not matches_alert_scope(
                sub.get("location"), event, sub.get("scope", "all"), sub.get("radius_km", 10)
            ):
                return None
            if not _has_news_for(sub, members, last):
                return None
            await self._send_one({"endpoint": sub["endpoint"], "keys": sub["keys"]}, payload)
            return "sent"
        except Exception as ex:
            response = getattr(ex, "response", None)
            if isinstance(ex, WebPushException) and response is not None \
                    and response.status_code in (404, 410):
                await self._remove_expired(sub)
                return "removed"
            logger.warning(f"PUSH_SEND_FAIL: host={_push_host(sub)} {_describe_error(ex)}")
            return "failed"

    async def _remove_expired(self, sub):
        self._notified.pop(sub["endpoint"], None)
        try:
            await asyncio.wait_for(
                self.db.delete_push_subscription(sub["endpoint"]), PUSH_DB_TIMEOUT_SECONDS
            )
            logger.info(f"PUSH_SUB_EXPIRED: removed host={_push_host(sub)}")
        except Exception as ex:
            logger.warning(f"PUSH_SUB_REMOVE_FAIL: host={_push_host(sub)} {_describe_error(ex)}")

    async def _save_last_notified(self, sub, last):
        """The push is already out: a failed write is logged, and memory keeps the record."""
        try:
            await asyncio.wait_for(
                self.db.set_last_notified(sub["endpoint"], last), PUSH_DB_TIMEOUT_SECONDS
            )
        except Exception as ex:
            logger.warning(f"PUSH_STATE_SAVE_FAIL: host={_push_host(sub)} {_describe_error(ex)}")
