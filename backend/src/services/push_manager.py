import asyncio
import json
import logging
import re
import secrets
import threading
import time
import traceback
from collections import Counter
from dataclasses import dataclass, field
from typing import NamedTuple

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
PUSH_TIMEOUT_SECONDS = 10  # limit for the connection and for each wait for data
PUSH_SEND_LIMIT_SECONDS = 12  # limit for the whole send
PUSH_HEADERS = {"Urgency": "high"}  # wake a phone that is in battery saving
PUSH_CONCURRENCY = 10
# One push host never holds all slots. A host is proven while its last send got an answer.
# The others get few slots, also together. Some of these are kept for them even when proven
# hosts have work: a real host must be able to prove itself again after a timeout.
PUSH_HOST_LIMIT = 8
PUSH_UNPROVEN_HOST_LIMIT = 2
PUSH_UNPROVEN_TOTAL_LIMIT = 4
PUSH_UNPROVEN_RESERVED = 2
PUSH_STUCK_LIMIT = 2  # this many given-up sends still running: no new send to the host
PUSH_STUCK_TOTAL_LIMIT = 50  # from here on, only hosts that answered before get sends
PUSH_DB_TIMEOUT_SECONDS = 5
PUSH_FIRST_READ_TIMEOUT_SECONDS = 30  # no list to fall back to yet
PUSH_FIRST_READ_RETRY_SECONDS = 3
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


# Strict, so that every URL parser finds the same host: no user name, no other port, and no
# spaces, backslashes or control characters. Browsers give endpoints in this form.
_ENDPOINT_RE = re.compile(r"https://([A-Za-z0-9][A-Za-z0-9.\-]*)(?::443)?(?:[/?#][!-\[\]-~]*)?")


def _endpoint_host(endpoint):
    """Host that a send to this endpoint connects to, or None if the endpoint is not valid."""
    match = _ENDPOINT_RE.fullmatch(endpoint) if isinstance(endpoint, str) else None
    return match.group(1).lower() if match else None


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
    host: str  # also for logs: the full endpoint is a secret URL
    notified: dict = field(default_factory=dict)  # newer than last_notified in `sub`
    tried: dict = field(default_factory=dict)  # event key -> broadcast number of the last send
    served: int = 0  # turn number of the last send; the longest-waiting phone goes first
    busy: bool = False

    @property
    def last(self):
        stored = self.sub.get("last_notified")
        # A damaged record must not cost the phone its alerts: treat it as empty.
        return {**(stored if isinstance(stored, dict) else {}), **self.notified}


class PushManager:
    """
    The newest state wins. A broadcast replaces the messages to send; it queues no copy.
    Each phone has at most one send running and one place in the queue. Its message is
    chosen only when a slot is free, from the newest state and the result of its last send.
    """

    def __init__(self, db_manager):
        self.db = db_manager
        self._vapid_ready = bool(VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY)
        self._messages = []  # newest state
        self._broadcast_no = 0
        self._latest_ids = set()
        self._phones = {}  # endpoint -> _Phone
        self._loaded = False  # a database read has filled _phones
        self._forgotten = set()  # endpoints deleted while a read was running
        # host -> {endpoint: _Phone}. First every phone with possible news, then the phones
        # that only need an update of an event they already know.
        self._queue, self._updates = {}, {}
        self._slots = Counter()  # host -> sends running
        self._proven_hosts = set()  # hosts that answered their last send
        self._answered_hosts = set()  # hosts that answered at least once
        self._pick_largest = False
        self._stuck = Counter()  # host -> given-up sends whose thread still runs
        self._stuck_logged = set()
        self._closed = False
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
        if not _endpoint_host(endpoint) or not keys.get("p256dh") or not keys.get("auth"):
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
        if not isinstance(endpoint, str) or not isinstance(client_token, str):
            return "unauthorized"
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
        if not isinstance(endpoint, str) or not isinstance(client_token, str):
            return False
        if not await self.db.verify_push_client(endpoint, client_token):
            return False
        deleted = await self.db.delete_push_subscription(endpoint)
        self._forget(endpoint)
        return deleted

    def _remember(self, endpoint, fields):
        """Keep the in-memory list current, in case the next database read fails."""
        phone = self._phones.setdefault(endpoint, _Phone({}, _endpoint_host(endpoint)))
        phone.sub = {**phone.sub, **fields}
        self._forgotten.discard(endpoint)

    def _forget(self, endpoint):
        if self._reading:
            self._forgotten.add(endpoint)  # the read may still return the deleted row
        phone = self._phones.pop(endpoint, None)
        if phone:
            self._unqueue(phone)

    def close(self):
        """Start no more sends. Send threads are daemons, so they do not hold up the exit."""
        self._closed = True

    async def _send_one(self, subscription_info, payload, host):
        """
        Run one blocking send on its own thread. After PUSH_SEND_LIMIT_SECONDS it is given
        up: the thread cannot be stopped, but it no longer takes a slot.
        """
        if self._closed:
            raise RuntimeError("push is closed")
        loop = asyncio.get_running_loop()
        done = loop.create_future()

        def finish(error):
            if done.cancelled():
                self._stuck[host] -= 1
                if not self._stuck[host]:
                    del self._stuck[host]
                self._wake.set()
            else:
                done.set_result(error)

        def work():
            error = None
            try:
                _send_webpush_sync(subscription_info, payload)
            except Exception as ex:
                error = ex
            try:
                loop.call_soon_threadsafe(finish, error)
            except RuntimeError:
                pass  # shutdown: the loop is closed

        threading.Thread(target=work, name="push", daemon=True).start()
        try:
            await asyncio.wait({done}, timeout=PUSH_SEND_LIMIT_SECONDS)
        finally:
            if not done.done():
                done.cancel()
                self._stuck[host] += 1
        if done.cancelled():
            raise TimeoutError("send limit reached")
        if done.result() is not None:
            raise done.result()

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
        self._wake.set()
        if not self._messages:
            self._queue.clear()
            self._updates.clear()
            self._need_read = False
            return
        self._stats["broadcasts"] += 1
        if not self._reading:  # a read in progress is recent enough
            self._need_read = True
        # Again only if the worker failed and a broadcast came while it was ending.
        while self._need_read and not self._running:
            try:
                await self._run()
            except Exception as ex:
                where = traceback.extract_tb(ex.__traceback__)[-1]
                logger.error(f"PUSH_WORKER_FAIL: {type(ex).__name__} in {where.name}:{where.lineno}")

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
                    # Phones of a stuck host stay queued until it recovers or the events end.
                    waiting = self._tasks or self._need_read or self._queue or self._updates
                    if not waiting:
                        break
                    self._wake.clear()
                    await self._wake.wait()
                    continue
                checked += 1
                try:
                    message, is_update = self._choose_message(phone)
                    if message is None:
                        continue
                    if is_update and not is_update_turn:
                        self._enqueue(self._updates, phone)  # new events for other phones first
                        continue
                    self._start_send(phone, message)
                except Exception as ex:
                    self._stats["failed"] += 1
                    logger.warning(f"PUSH_SUB_FAIL: host={phone.host} {_describe_error(ex)}")
        finally:
            for task in self._tasks:
                task.cancel()
            await asyncio.gather(*self._tasks, return_exceptions=True)
            self._queue.clear()
            self._updates.clear()
            # A task cancelled before its first step did not run its own cleanup.
            self._slots.clear()
            for phone in self._phones.values():
                phone.busy = False
            self._stuck_logged.clear()
            self._running = self._reading = False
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
        """Read the list, then queue every phone. Until a first read works, keep trying."""
        try:
            while True:
                self._forgotten.clear()
                limit = PUSH_DB_TIMEOUT_SECONDS if self._loaded else PUSH_FIRST_READ_TIMEOUT_SECONDS
                try:
                    rows = await asyncio.wait_for(self.db.list_push_subscriptions(), limit)
                    self._load(rows)
                    break
                except Exception as ex:
                    if self._loaded:
                        logger.warning(
                            f"PUSH_SUBS_FALLBACK: database read failed ({type(ex).__name__}), "
                            f"using the last list of {len(self._phones)} subscribers"
                        )
                        break
                    logger.error(
                        f"PUSH_SUBS_READ_FAIL: {type(ex).__name__}, and no earlier list: "
                        f"nobody notified yet, next try in {PUSH_FIRST_READ_RETRY_SECONDS}s"
                    )
                await asyncio.sleep(PUSH_FIRST_READ_RETRY_SECONDS)
                if not self._messages:
                    return
        finally:
            self._reading = False
        self._stats["subscribers"] = len(self._phones)
        self._queue.clear()
        self._updates.clear()
        for phone in sorted(self._phones.values(), key=lambda p: p.served):
            self._enqueue(self._queue, phone)

    def _load(self, rows):
        """Replace the list of phones. A malformed row is skipped, the others are used."""
        phones, skipped = {}, 0
        for sub in rows:
            try:
                endpoint = sub["endpoint"]
                host = _endpoint_host(endpoint)
                if host is None:
                    raise ValueError("bad endpoint")
                if endpoint in self._forgotten:
                    continue
                phone = phones[endpoint] = self._phones.get(endpoint) or _Phone(sub, host)
                phone.sub = sub
            except Exception:
                skipped += 1
        if skipped:
            self._stats["failed"] += skipped
            logger.warning(f"PUSH_SUB_SKIPPED: {skipped} malformed subscription rows")
        self._phones = phones
        self._loaded = True
        hosts = {phone.host for phone in phones.values()}
        self._proven_hosts &= hosts
        self._answered_hosts &= hosts

    def _unqueue(self, phone):
        endpoint = phone.sub.get("endpoint")
        for queue in (self._queue, self._updates):
            waiting = queue.get(phone.host)
            if waiting and waiting.pop(endpoint, None) and not waiting:
                del queue[phone.host]

    def _enqueue(self, queue, phone):
        """A busy phone is not queued: it is queued again when its send ends."""
        if phone.busy or not self._messages:
            return
        self._unqueue(phone)
        queue.setdefault(phone.host, {})[phone.sub["endpoint"]] = phone

    def _next_phone(self):
        """(phone, True if it waited for an update), or (None, False) if none may send now."""
        if self._slots.total() >= PUSH_CONCURRENCY:
            return None, False
        unproven = sum(n for host, n in self._slots.items() if host not in self._proven_hosts)
        if unproven < PUSH_UNPROVEN_RESERVED:
            order = (False, True)
        elif unproven < PUSH_UNPROVEN_TOTAL_LIMIT:
            order = (True, False)
        else:
            order = (True,)
        for queue in (self._queue, self._updates):
            for proven in order:
                host = self._pick_host(queue, proven)
                if host is not None:
                    waiting = queue.pop(host)
                    phone = waiting.pop(next(iter(waiting)))
                    if waiting:
                        queue[host] = waiting  # to the end: hosts take turns
                    return phone, queue is self._updates
        return None, False

    def _pick_host(self, queue, proven):
        allowed = (
            host for host in queue
            if (host in self._proven_hosts) == proven and self._may_send(host, proven)
        )
        if proven:
            return next(allowed, None)
        # Every second pick is the host with the most phones waiting: many small hosts that
        # do not answer must not keep a large one from its first send.
        self._pick_largest = not self._pick_largest
        if self._pick_largest:
            return max(allowed, key=lambda host: len(queue[host]), default=None)
        return next(allowed, None)

    def _may_send(self, host, proven):
        stuck = self._stuck.get(host, 0)
        if stuck >= PUSH_STUCK_LIMIT:
            self._log_stuck_once(
                host, f"PUSH_HOST_STUCK: host={host} has {stuck} sends that do not end, "
                "no new sends to it until they do")
            return False
        if (stuck or host not in self._answered_hosts) \
                and self._stuck.total() >= PUSH_STUCK_TOTAL_LIMIT:
            self._log_stuck_once(
                None, f"PUSH_STUCK_LIMIT: {self._stuck.total()} sends do not end, "
                "new sends only to hosts that answered before")
            return False
        limit = PUSH_HOST_LIMIT if proven else PUSH_UNPROVEN_HOST_LIMIT
        return self._slots.get(host, 0) + stuck < limit

    def _log_stuck_once(self, key, text):
        """Once per burst for each key."""
        if key not in self._stuck_logged:
            self._stuck_logged.add(key)
            logger.warning(text)

    def _host_answered(self, host):
        self._proven_hosts.add(host)
        self._answered_hosts.add(host)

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
                logger.warning(f"PUSH_SUB_FAIL: host={phone.host} {_describe_error(ex)}")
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
        self._slots[phone.host] += 1
        self._spawn(self._send_to_phone(phone, message))

    async def _send_to_phone(self, phone, message):
        """Send one message, then give the phone back to the queue. Errors stay inside."""
        host = phone.host
        try:
            try:
                await self._send_one(
                    {"endpoint": phone.sub["endpoint"], "keys": phone.sub["keys"]}, message.payload, host
                )
            finally:
                self._slots[host] -= 1
                if not self._slots[host]:
                    del self._slots[host]
                self._wake.set()
            self._host_answered(host)
            self._stats["sent"] += 1
            last = phone.last
            for m in message.members.values():
                last[m.get("id", "")] = build_alert_notify_key(m)
            phone.notified = _prune_last_notified(last, self._latest_ids)
            await self._save_last_notified(phone, phone.notified)
        except Exception as ex:
            response = getattr(ex, "response", None)
            if response is not None:
                self._host_answered(host)
            elif isinstance(ex, OSError):  # a timeout, or any network error of requests
                self._proven_hosts.discard(host)
            if isinstance(ex, WebPushException) and response is not None \
                    and response.status_code in (404, 410):
                self._stats["removed"] += 1
                await self._remove_expired(phone)
                return
            self._stats["failed"] += 1
            logger.warning(f"PUSH_SEND_FAIL: host={host} {_describe_error(ex)}")
        finally:
            phone.busy = False
            if self._phones.get(phone.sub["endpoint"]) is phone:
                self._enqueue(self._queue, phone)

    async def _remove_expired(self, phone):
        try:
            await asyncio.wait_for(
                self.db.delete_push_subscription(phone.sub["endpoint"]), PUSH_DB_TIMEOUT_SECONDS
            )
            logger.info(f"PUSH_SUB_EXPIRED: removed host={phone.host}")
        except Exception as ex:
            logger.warning(f"PUSH_SUB_REMOVE_FAIL: host={phone.host} {_describe_error(ex)}")
        finally:
            self._forget(phone.sub["endpoint"])

    async def _save_last_notified(self, phone, last):
        """The push is already out: a failed write is logged, and memory keeps the record."""
        try:
            await asyncio.wait_for(
                self.db.set_last_notified(phone.sub["endpoint"], last), PUSH_DB_TIMEOUT_SECONDS
            )
        except Exception as ex:
            logger.warning(f"PUSH_STATE_SAVE_FAIL: host={phone.host} {_describe_error(ex)}")
