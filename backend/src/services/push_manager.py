import asyncio
import json
import logging
import re
import secrets
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import NamedTuple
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
# One push host never holds all slots. A host that timed out or refused the connection
# gets few, until a send to it works again.
PUSH_HOST_LIMIT = 8
PUSH_FAILING_HOST_LIMIT = 2
PUSH_DB_TIMEOUT_SECONDS = 5
_YIELD_EVERY = 50  # phones checked before other work (polling) gets a turn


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


class _Message(NamedTuple):
    """One event of the newest broadcast, ready to send."""
    key: str
    event: dict
    members: dict
    payload: str


@dataclass(eq=False)
class _Phone:
    """One subscriber and what this process knows about it."""
    sub: dict
    notified: dict = field(default_factory=dict)  # newer than last_notified in `sub`
    tried: dict = field(default_factory=dict)  # event key -> broadcast number of the last send
    served: int = 0  # turn number of the last send; the longest-waiting phone goes first
    busy: bool = False

    @property
    def last(self):
        return {**(self.sub.get("last_notified") or {}), **self.notified}


class PushManager:
    """
    The newest state wins. A broadcast replaces the messages to send; it queues no copy.
    Each phone has at most one send running and one place in the queue. Its message is
    chosen only when a slot is free, from the newest state and the result of its last send.
    """

    def __init__(self, db_manager):
        self.db = db_manager
        self._vapid_ready = bool(VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY)
        # Own threads: the default pool has only a few on a small server.
        self._executor = ThreadPoolExecutor(PUSH_CONCURRENCY, thread_name_prefix="push")
        self._messages = []  # newest state
        self._broadcast_no = 0
        self._latest_ids = set()
        self._phones = {}  # endpoint -> _Phone, from the last good database read
        # host -> {endpoint: _Phone}. First every phone with possible news, then the phones
        # that only need an update of an event they already know.
        self._queue, self._updates = {}, {}
        self._slots = Counter()  # host -> sends running
        self._failing_hosts = set()
        self._turn = 0
        self._tasks = set()
        self._wake = asyncio.Event()
        self._running = self._reading = self._need_read = False
        self._stats = Counter()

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
        self._remember(endpoint, {
            k: v for k, v in doc.items() if k != "last_notified" and v is not None
        })
        return True, None, client_token

    async def update_location(self, endpoint, lat, lng, client_token):
        if self.db is None or self.db.db is None:
            return "unavailable"
        if not await self.db.verify_push_client(endpoint, client_token):
            return "unauthorized"
        matched = await self.db.update_push_location(endpoint, float(lat), float(lng))
        if not matched:
            return "not_found"
        if endpoint in self._phones:
            self._remember(endpoint, {"location": [float(lat), float(lng)]})
        return "ok"

    async def delete_subscription(self, endpoint, client_token):
        if self.db is None or self.db.db is None:
            return False
        if not await self.db.verify_push_client(endpoint, client_token):
            return False
        self._forget(endpoint)
        return await self.db.delete_push_subscription(endpoint)

    def _remember(self, endpoint, fields):
        """Keep the in-memory list current, in case the next database read fails."""
        phone = self._phones.setdefault(endpoint, _Phone(sub={}))
        phone.sub = {**phone.sub, **fields}

    def _forget(self, endpoint):
        phone = self._phones.pop(endpoint, None)
        if phone:
            self._unqueue(phone)

    def close(self):
        """Take no more sends. A send that already runs ends by its own timeout."""
        self._executor.shutdown(wait=False, cancel_futures=True)

    async def _send_one(self, subscription_info, payload):
        await asyncio.get_running_loop().run_in_executor(
            self._executor, _send_webpush_sync, subscription_info, payload
        )

    @staticmethod
    def _build_messages(events, active_events):
        """One message for each event that may be pushed."""
        messages = []
        for event in events or []:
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
                messages.append(_Message(
                    event.get("id") or payload, event, _event_members(event, active_events), payload
                ))
            except Exception as ex:
                logger.error(f"PUSH_EVENT_SKIPPED: {event.get('id')} {ex}", exc_info=True)
        return messages

    async def notify_matching_subscriptions(self, events, active_events=None):
        """
        Replace the newest state and push what is new in it. Call it with an empty list when
        no event is left. If sends are already running, they continue with the new state and
        this call returns at once; otherwise it returns when all phones are done.
        """
        if not self.is_configured():
            return
        self._messages = self._build_messages(events, active_events)
        self._latest_ids = collect_broadcast_track_ids(events)
        self._broadcast_no += 1
        if not self._messages:
            self._queue.clear()
            self._updates.clear()
            self._need_read = False
            return
        self._stats["broadcasts"] += 1
        if not self._reading:  # a read in progress is recent enough
            self._need_read = True
        self._wake.set()
        if not self._running:
            await self._run()

    async def _run(self):
        """Work until no phone needs anything. Only one runs at a time."""
        self._running = True
        started = time.monotonic()
        checked = 0
        try:
            while True:
                if self._need_read and not self._reading:
                    self._need_read, self._reading = False, True
                    self._spawn(self._read_subscribers())
                if checked >= _YIELD_EVERY:
                    checked = 0
                    await asyncio.sleep(0)
                phone, is_update_turn = self._next_phone()
                if phone is None:
                    if not self._tasks and not self._need_read:
                        break
                    self._wake.clear()
                    await self._wake.wait()
                    continue
                checked += 1
                message, is_update = self._choose_message(phone)
                if message is None:
                    continue
                if is_update and not is_update_turn:
                    self._enqueue(self._updates, phone)  # new events for other phones first
                    continue
                self._start_send(phone, message)
        finally:
            for task in self._tasks:
                task.cancel()
            await asyncio.gather(*self._tasks, return_exceptions=True)
            self._queue.clear()
            self._updates.clear()
            self._running = self._reading = self._need_read = False
            stats, self._stats = self._stats, Counter()
            logger.info(
                f"PUSH_FANOUT: broadcasts={stats['broadcasts']} subscribers={stats['subscribers']} "
                f"sent={stats['sent']} failed={stats['failed']} removed={stats['removed']} "
                f"duration={time.monotonic() - started:.1f}s"
            )

    def _spawn(self, coro):
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._on_task_done)

    def _on_task_done(self, task):
        self._tasks.discard(task)
        if not task.cancelled() and task.exception():
            logger.error(f"PUSH_TASK_FAIL: {type(task.exception()).__name__}")
        self._wake.set()

    async def _read_subscribers(self):
        try:
            rows = await asyncio.wait_for(
                self.db.list_push_subscriptions(), PUSH_DB_TIMEOUT_SECONDS
            )
            phones = {}
            for sub in rows:
                endpoint = sub.get("endpoint")
                if not endpoint:
                    self._stats["failed"] += 1
                    logger.warning("PUSH_SUB_FAIL: subscription without endpoint")
                    continue
                phone = phones[endpoint] = self._phones.get(endpoint) or _Phone(sub=sub)
                phone.sub = sub
            self._phones = phones
        except Exception as ex:
            if self._phones:
                logger.warning(
                    f"PUSH_SUBS_FALLBACK: database read failed ({type(ex).__name__}), "
                    f"using the last list of {len(self._phones)} subscribers"
                )
            else:
                logger.error(
                    f"PUSH_SUBS_READ_FAIL: {type(ex).__name__}, and no earlier list: nobody notified"
                )
        finally:
            self._reading = False
        self._stats["subscribers"] = len(self._phones)
        self._queue.clear()
        self._updates.clear()
        for phone in sorted(self._phones.values(), key=lambda p: p.served):
            self._enqueue(self._queue, phone)

    def _unqueue(self, phone):
        host, endpoint = _push_host(phone.sub), phone.sub.get("endpoint")
        for queue in (self._queue, self._updates):
            waiting = queue.get(host)
            if waiting and waiting.pop(endpoint, None) and not waiting:
                del queue[host]

    def _enqueue(self, queue, phone):
        """A busy phone is not queued: it is queued again when its send ends."""
        if phone.busy or not self._messages:
            return
        self._unqueue(phone)
        queue.setdefault(_push_host(phone.sub), {})[phone.sub["endpoint"]] = phone

    def _next_phone(self):
        """(phone, True if it waited for an update), or (None, False) if none may send now."""
        if self._slots.total() < PUSH_CONCURRENCY:
            for queue in (self._queue, self._updates):
                for host in queue:
                    failing = host in self._failing_hosts
                    limit = PUSH_FAILING_HOST_LIMIT if failing else PUSH_HOST_LIMIT
                    if self._slots[host] >= limit:
                        continue
                    waiting = queue.pop(host)
                    phone = waiting.pop(next(iter(waiting)))
                    if waiting:
                        queue[host] = waiting  # to the end: hosts take turns
                    return phone, queue is self._updates
        return None, False

    def _choose_message(self, phone):
        """
        (message, True if it can wait for new events of other phones), or (None, False).
        New events go first, then the event that waited longest. An event is tried once per
        broadcast, so a failed send is repeated only if a newer broadcast came.
        """
        sub, last = phone.sub, phone.last
        best, best_rank = None, None
        for message in self._messages:
            tried = phone.tried.get(message.key, 0)
            if tried == self._broadcast_no:
                continue
            try:
                if not matches_alert_scope(
                    sub.get("location"), message.event,
                    sub.get("scope", "all"), sub.get("radius_km", 10),
                ) or not _has_news_for(sub, message.members, last):
                    continue
            except Exception as ex:
                phone.tried[message.key] = self._broadcast_no
                self._stats["failed"] += 1
                logger.warning(f"PUSH_SUB_FAIL: host={_push_host(sub)} {_describe_error(ex)}")
                continue
            known = any(mid in last or m.get("restored") for mid, m in message.members.items())
            rank = (known, tried)
            if best is None or rank < best_rank:
                best, best_rank = message, rank
        # With a radius or exact scope, growth means a new siren near the user: no waiting.
        return best, bool(best and best_rank[0] and sub.get("scope", "all") == "all")

    def _start_send(self, phone, message):
        self._turn += 1
        phone.busy, phone.served = True, self._turn
        keys = {m.key for m in self._messages}
        phone.tried = {k: n for k, n in phone.tried.items() if k in keys}
        phone.tried[message.key] = self._broadcast_no
        host = _push_host(phone.sub)
        self._slots[host] += 1
        self._spawn(self._send_to_phone(phone, message, host))

    async def _send_to_phone(self, phone, message, host):
        """Send one message, then give the phone back to the queue. Errors stay inside."""
        try:
            try:
                await self._send_one(
                    {"endpoint": phone.sub["endpoint"], "keys": phone.sub["keys"]}, message.payload
                )
            finally:
                self._slots[host] -= 1
                if not self._slots[host]:
                    del self._slots[host]
                self._wake.set()
            self._failing_hosts.discard(host)
            self._stats["sent"] += 1
            last = phone.last
            for m in message.members.values():
                last[m.get("id", "")] = build_alert_notify_key(m)
            phone.notified = _prune_last_notified(last, self._latest_ids)
            await self._save_last_notified(phone.sub, phone.notified)
        except Exception as ex:
            response = getattr(ex, "response", None)
            if isinstance(ex, WebPushException) and response is not None \
                    and response.status_code in (404, 410):
                self._stats["removed"] += 1
                await self._remove_expired(phone.sub)
                return
            if isinstance(ex, OSError):  # includes every network error of requests
                self._failing_hosts.add(host)
            self._stats["failed"] += 1
            logger.warning(f"PUSH_SEND_FAIL: host={host} {_describe_error(ex)}")
        finally:
            phone.busy = False
            if self._phones.get(phone.sub["endpoint"]) is phone:
                self._enqueue(self._queue, phone)

    async def _remove_expired(self, sub):
        self._forget(sub["endpoint"])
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
