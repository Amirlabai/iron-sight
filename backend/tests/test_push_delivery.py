"""Push fan-out: delivery options, concurrency, overlapping fan-outs, and isolation from polling."""

import asyncio
import base64
import json
import logging
import string
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from pywebpush import WebPushException

from src import main as main_module
from src.core.event_store import EventStore
from src.services import push_manager as pm
from src.services.push_manager import PushManager

FCM = "https://fcm.googleapis.com/fcm/send/SECRET-TOKEN-ONE"
APPLE = "https://web.push.apple.com/SECRET-TOKEN-TWO"
WEBPUSH = "src.services.push_manager.webpush"


def _sub(endpoint, **extra):
    return {
        "endpoint": endpoint, "keys": {"p256dh": "a", "auth": "b"},
        "scope": "all", "radius_km": 10, "location": None, "last_notified": {}, **extra,
    }


def _event(eid="live-1", **extra):
    return {
        "id": eid, "category": "missiles", "title": "Salvo",
        "all_cities": [{"name": "Tel Aviv", "coords": [32.08, 34.78]}], **extra,
    }


def _manager(subs):
    """Manager over a fake database. Every read returns fresh copies, as MongoDB does."""
    rows = {s["endpoint"]: json.dumps(s) for s in subs}

    async def list_subs():
        return [json.loads(r) for r in rows.values()]

    async def save(endpoint, last):
        if endpoint in rows:
            rows[endpoint] = json.dumps({**json.loads(rows[endpoint]), "last_notified": last})

    async def delete(endpoint):
        return rows.pop(endpoint, None) is not None

    db = MagicMock()
    db.list_push_subscriptions = AsyncMock(side_effect=list_subs)
    db.set_last_notified = AsyncMock(side_effect=save)
    db.delete_push_subscription = AsyncMock(side_effect=delete)
    mgr = PushManager(db)
    mgr._vapid_ready = True
    return mgr


def _http_error(code, body=""):
    return WebPushException("Push failed", response=MagicMock(status_code=code, text=body))


class FakeWebpush:
    """Stands in for webpush(). `gates` hold an endpoint's send; `errors` are raised once each."""

    def __init__(self):
        self.sent = []  # (endpoint, alert id), successful sends only
        self.calls = []
        self.started = {}
        self.gates = {}
        self.errors = {}

    def hold(self, endpoint):
        self.started[endpoint] = threading.Event()
        self.gates[endpoint] = threading.Event()
        return self.gates[endpoint]

    def __call__(self, **kwargs):
        endpoint = kwargs["subscription_info"]["endpoint"]
        self.calls.append(kwargs)
        if endpoint in self.gates:
            self.started[endpoint].set()
            assert self.gates[endpoint].wait(DEADLINE), "gate was never opened"
        errors = self.errors.get(endpoint)
        if errors:
            raise errors.pop(0)
        self.sent.append((endpoint, json.loads(kwargs["data"])["alertId"]))


@pytest.fixture
def fake():
    f = FakeWebpush()
    with patch(WEBPUSH, f):
        yield f
    for gate in f.gates.values():
        gate.set()


# Ends a test that hangs. Long, because a loaded CI machine can be slow; no test waits for it.
DEADLINE = 60


def _give_up_only_on(monkeypatch, mgr, text):
    """
    Short send limit for hosts with `text` in the name. Other sends get DEADLINE, so that a
    slow machine cannot make a healthy send look stuck. _send_one() reads the limit before
    its first wait, so sends cannot see each other's value.
    """
    send_one = mgr._send_one

    async def limited(subscription_info, payload, host):
        monkeypatch.setattr(pm, "PUSH_SEND_LIMIT_SECONDS", 0.02 if text in host else DEADLINE)
        await send_one(subscription_info, payload, host)

    mgr._send_one = limited


async def _until(condition, timeout=DEADLINE):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "condition not reached in time"
        await asyncio.sleep(0.005)


class TestDeliveryOptions:
    async def test_each_push_host_gets_its_own_token_audience(self):
        """Real pywebpush, fake HTTP: read `aud` out of the signed token of each request."""
        key = ec.generate_private_key(ec.SECP256R1())
        b64 = lambda raw: base64.urlsafe_b64encode(raw).rstrip(b"=").decode()  # noqa: E731
        vapid_key = b64(key.private_numbers().private_value.to_bytes(32, "big"))
        keys = {
            "p256dh": b64(key.public_key().public_bytes(
                serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)),
            "auth": b64(b"0123456789abcdef"),
        }
        aud = {}

        def post(url, headers=None, **_):
            token = headers["authorization"].split("t=")[1].split(",")[0].split(".")[1]
            claims = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
            aud[url] = claims["aud"]
            return MagicMock(status_code=201)

        mgr = _manager([_sub(FCM, keys=keys), _sub(APPLE, keys=keys)])
        with patch("requests.post", post), patch.object(pm, "VAPID_PRIVATE_KEY", vapid_key):
            await mgr.notify_matching_subscriptions([_event()])

        assert aud == {
            FCM: "https://fcm.googleapis.com",
            APPLE: "https://web.push.apple.com",
        }

    async def test_ttl_timeout_and_urgency_are_passed(self, fake):
        await _manager([_sub(FCM)]).notify_matching_subscriptions([_event()])
        call = fake.calls[0]
        assert call["ttl"] == 120
        assert call["timeout"] == 10
        assert call["headers"] == {"Urgency": "high"}


class TestConcurrency:
    async def test_ten_sends_are_in_flight_at_once_and_never_more(self):
        # A small server has few default threads: sends must not depend on them.
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=1))
        all_ten = threading.Barrier(10)
        lock = threading.Lock()
        running, peak = 0, 0

        def send(**_):
            nonlocal running, peak
            with lock:
                running += 1
                peak = max(peak, running)
            try:
                all_ten.wait(DEADLINE)
            finally:
                with lock:
                    running -= 1

        mgr = _manager([_sub(f"https://push{i % 2}.example/{i}") for i in range(20)])
        mgr._proven_hosts = {"push0.example", "push1.example"}
        with patch(WEBPUSH, send):
            await mgr.notify_matching_subscriptions([_event()])
        assert mgr.db.set_last_notified.await_count == 20
        assert peak == 10


class TestFailures:
    @pytest.mark.parametrize("error", [
        ConnectionError("boom"), ValueError("bad key"), _http_error(500), _http_error(429),
    ])
    async def test_one_failing_subscriber_does_not_stop_the_others(self, fake, error):
        fake.errors[FCM] = [error]
        mgr = _manager([_sub(FCM), _sub(APPLE)])
        await mgr.notify_matching_subscriptions([_event()])
        assert fake.sent == [(APPLE, "live-1")]
        mgr.db.delete_push_subscription.assert_not_awaited()
        # Not marked as notified: the next broadcast tries again, for that one only.
        await mgr.notify_matching_subscriptions([_event()])
        assert fake.sent == [(APPLE, "live-1"), (FCM, "live-1")]

    async def test_broken_subscription_row_does_not_stop_the_others(self, fake):
        broken = _sub(FCM)
        del broken["keys"]
        await _manager([broken, _sub(APPLE)]).notify_matching_subscriptions([_event()])
        assert fake.sent == [(APPLE, "live-1")]

    @pytest.mark.parametrize("code", [404, 410])
    async def test_expired_subscription_is_removed(self, fake, code):
        fake.errors[FCM] = [_http_error(code)]
        mgr = _manager([_sub(FCM), _sub(APPLE)])
        await mgr.notify_matching_subscriptions([_event("a"), _event("b")])
        mgr.db.delete_push_subscription.assert_awaited_once_with(FCM)
        assert fake.sent == [(APPLE, "a"), (APPLE, "b")]

    async def test_failed_database_write_does_not_repeat_the_push(self, fake):
        mgr = _manager([_sub(FCM), _sub(APPLE)])
        mgr.db.set_last_notified.side_effect = RuntimeError("db down")
        await mgr.notify_matching_subscriptions([_event()])
        await mgr.notify_matching_subscriptions([_event()])
        assert sorted(fake.sent) == [(FCM, "live-1"), (APPLE, "live-1")]


class TestDedupe:
    async def test_last_notified_from_database_is_respected_and_saved(self, fake):
        mgr = _manager([_sub(FCM, last_notified={"live-1": "live-1:1"}), _sub(APPLE)])
        await mgr.notify_matching_subscriptions([_event()])
        assert fake.sent == [(APPLE, "live-1")]
        mgr.db.set_last_notified.assert_awaited_once_with(APPLE, {"live-1": "live-1:1"})

    async def test_simulation_is_never_sent(self, fake):
        mgr = _manager([_sub(FCM)])
        await mgr.notify_matching_subscriptions([_event("sim", is_simulation=True), _event("real")])
        assert fake.sent == [(FCM, "real")]


def _growing(towns):
    return _event("a", all_cities=[
        {"name": f"town{i}", "coords": [32.08, 34.78]} for i in range(towns)
    ])


class TestOverlappingBroadcasts:
    """
    While a send is held, notify_matching_subscriptions() only replaces the state and returns,
    so each `await` below really happens during that send.
    """

    async def _hold_first_send(self, fake, mgr, events, endpoint=FCM):
        gate = fake.hold(endpoint)
        first = asyncio.create_task(mgr.notify_matching_subscriptions(events))
        await _until(fake.started[endpoint].is_set)
        return gate, first

    async def test_same_event_is_sent_once(self, fake):
        mgr = _manager([_sub(FCM), _sub(APPLE)])
        gate, first = await self._hold_first_send(fake, mgr, [_event()])
        await mgr.notify_matching_subscriptions([_event()])
        assert not first.done()
        gate.set()
        await first
        assert sorted(fake.sent) == [(FCM, "live-1"), (APPLE, "live-1")]

    async def test_failed_send_is_repeated_when_a_broadcast_came_meanwhile(self, fake):
        fake.errors[FCM] = [ConnectionError("boom")]
        mgr = _manager([_sub(FCM)])
        gate, first = await self._hold_first_send(fake, mgr, [_event()])
        await mgr.notify_matching_subscriptions([_event()])
        gate.set()
        await first
        assert len(fake.calls) == 2
        assert fake.sent == [(FCM, "live-1")]

    async def test_many_broadcasts_give_one_follow_up_with_the_newest_state(self, fake):
        others = [f"https://other.example/{i}" for i in range(5)]
        mgr = _manager([_sub(FCM)] + [_sub(e) for e in others])
        gate, first = await self._hold_first_send(fake, mgr, [_growing(1)])
        peak = 0
        for towns in range(2, 52):
            await mgr.notify_matching_subscriptions([_growing(towns)])
            # Let the idle phones catch up, so that work could pile up for the held one.
            await _until(lambda n=towns: all(
                mgr._phones[e].notified.get("a") == f"a:{n}" for e in others))
            peak = max(peak, len(asyncio.all_tasks()))
        gate.set()
        await first
        bodies = [json.loads(c["data"])["body"] for c in fake.calls
                  if c["subscription_info"]["endpoint"] == FCM]
        assert bodies == [pm.format_push_body(_growing(1)), pm.format_push_body(_growing(51))]
        # This test, the worker, one database read, and at most one task per phone.
        assert peak <= 3 + 6
        assert not mgr._tasks and not mgr._queue and not mgr._updates and not mgr._slots

    async def test_new_event_reaches_idle_phones_during_a_held_send(self, fake):
        mgr = _manager([_sub(FCM), _sub(APPLE)])
        gate, first = await self._hold_first_send(fake, mgr, [_event("a")])
        await mgr.notify_matching_subscriptions([_event("a"), _event("b")])
        await _until(lambda: (APPLE, "b") in fake.sent)
        assert not first.done() and not [s for s in fake.sent if s[0] == FCM]
        gate.set()
        await first
        assert sorted(fake.sent) == [(FCM, "a"), (FCM, "b"), (APPLE, "a"), (APPLE, "b")]

    @pytest.mark.parametrize("left", [[], [_event("a")]])
    async def test_nothing_is_sent_for_an_event_that_ended_while_waiting(self, fake, left):
        mgr = _manager([_sub(FCM), _sub(APPLE)])
        gate, first = await self._hold_first_send(fake, mgr, [_event("a")])
        await mgr.notify_matching_subscriptions([_event("a"), _event("b")])
        await _until(lambda: (APPLE, "b") in fake.sent)  # "b" now waits for FCM only
        await mgr.notify_matching_subscriptions(left)
        gate.set()
        await first
        assert (FCM, "b") not in fake.sent
        assert (FCM, "a") in fake.sent

    async def test_new_event_goes_before_updates_of_a_known_event(self, fake):
        scoped = _sub(APPLE, scope="radius", location=[31.25, 34.79])
        knows_b = _sub("https://ok.example/1", last_notified={"a": "a:1", "b": "b:1"})
        mgr = _manager([knows_b, _sub(FCM, last_notified={"a": "a:1"}), scoped])
        south = _event("b", all_cities=[{"name": "Beer Sheva", "coords": [31.25, 34.79]}])
        with patch.object(pm, "PUSH_CONCURRENCY", 1):
            await mgr.notify_matching_subscriptions([_growing(2), south])
        assert fake.sent == [
            (FCM, "b"), (APPLE, "b"), (knows_b["endpoint"], "a"), (FCM, "a"),
        ]


class TestDeadHost:
    async def test_dead_host_leaves_slots_for_other_hosts(self):
        release, lock = threading.Event(), threading.Lock()
        dead_running, second_wave, too_many, sent = 0, [], [], []
        over_limit = threading.Barrier(pm.PUSH_UNPROVEN_HOST_LIMIT + 1)

        def send(subscription_info, **_):
            nonlocal dead_running
            endpoint = subscription_info["endpoint"]
            if "dead" not in endpoint:
                sent.append(endpoint)
                return
            with lock:
                dead_running += 1
            try:
                if release.is_set():
                    second_wave.append(endpoint)
                    try:
                        over_limit.wait(0.1)  # passes only if too many run together
                        too_many.append(endpoint)
                    except threading.BrokenBarrierError:
                        pass
                assert release.wait(DEADLINE)
                raise ConnectionError("timeout")
            finally:
                with lock:
                    dead_running -= 1

        mgr = _manager([_sub(f"https://dead.example/{i}") for i in range(30)]
                       + [_sub(f"https://ok.example/{i}") for i in range(30)])
        mgr._proven_hosts = {"dead.example"}  # it worked until now
        with patch(WEBPUSH, send):
            run = asyncio.create_task(mgr.notify_matching_subscriptions([_event()]))
            try:
                await _until(lambda: len(sent) == 30)  # all healthy phones, none released
                await _until(lambda: dead_running == pm.PUSH_HOST_LIMIT)
                assert mgr._slots["dead.example"] == pm.PUSH_HOST_LIMIT < pm.PUSH_CONCURRENCY
            finally:
                release.set()
            await run
        # After the first failure the host gets few slots.
        assert len(second_wave) == 30 - pm.PUSH_HOST_LIMIT
        assert not too_many


class TestStuckSend:
    @pytest.mark.parametrize("slots", [2, 10])  # 2: the stuck host can hold every slot
    async def test_stuck_host_gives_back_slots_and_gets_no_third_send(
        self, caplog, monkeypatch, slots
    ):
        never, lock, calls, sent = threading.Event(), threading.Lock(), [], []

        def send(subscription_info, data, **_):
            endpoint, alert = subscription_info["endpoint"], json.loads(data)["alertId"]
            if "stuck" in endpoint:
                with lock:
                    calls.append(endpoint)
                never.wait(DEADLINE)
            sent.append((endpoint, alert))

        stuck = [f"https://stuck.example/{i}" for i in range(6)]
        healthy = [f"https://ok.example/{i}" for i in range(3)]
        mgr = _manager([_sub(e) for e in stuck + healthy])
        _give_up_only_on(monkeypatch, mgr, "stuck")
        with patch(WEBPUSH, send), patch.object(pm, "PUSH_CONCURRENCY", slots):
            run = asyncio.create_task(mgr.notify_matching_subscriptions([_event("a")]))
            try:
                await _until(lambda: {(e, "a") for e in healthy} <= set(sent))
                await _until(lambda: mgr._stuck["stuck.example"] == 2)
                await mgr.notify_matching_subscriptions([_event("a"), _event("b")])
                await _until(lambda: {(e, "b") for e in healthy} <= set(sent))
                await _until(lambda: not mgr._slots)  # the loop hears of a finished send later
                await _until(lambda: len(calls) == 2)  # a given-up thread can start late
                assert mgr._stuck == {"stuck.example": 2}  # no third send, started or not
                assert caplog.text.count("PUSH_HOST_STUCK") == 1
                assert "PUSH_SEND_FAIL: host=stuck.example TimeoutError" in caplog.text
            finally:
                never.set()
            # The host ends its sends: its phones are served, without a new broadcast.
            await asyncio.wait_for(run, DEADLINE)
        assert {(e, a) for e in stuck for a in "ab"} <= set(sent)

    @pytest.mark.parametrize("dead_first", [True, False])
    @pytest.mark.parametrize("proven", [True, False])
    async def test_many_dead_hosts_do_not_hold_up_a_healthy_one(self, dead_first, proven):
        never, lock, sent = threading.Event(), threading.Lock(), []
        dead_running, dead_peak = 0, 0

        def send(subscription_info, data, **_):
            nonlocal dead_running, dead_peak
            endpoint = subscription_info["endpoint"]
            if "dead" in endpoint:
                with lock:
                    dead_running += 1
                    dead_peak = max(dead_peak, dead_running)
                never.wait(DEADLINE)
                raise ConnectionError("x")
            sent.append((endpoint, json.loads(data)["alertId"]))

        dead = [_sub(f"https://dead{i}.example/x") for i in range(100)]
        healthy = [_sub(f"https://ok.example/{i}") for i in range(60)]
        mgr = _manager(dead + healthy if dead_first else healthy + dead)
        if proven:
            mgr._proven_hosts = {"ok.example"}
        with patch(WEBPUSH, send):  # dead sends keep their slots for the whole test
            run = asyncio.create_task(mgr.notify_matching_subscriptions([_event("a")]))
            try:
                await _until(lambda: len(sent) == 60)
                await mgr.notify_matching_subscriptions([_event("a"), _event("b")])
                await _until(lambda: len(sent) == 120)
                assert dead_peak <= pm.PUSH_UNPROVEN_TOTAL_LIMIT
            finally:
                await mgr.notify_matching_subscriptions([])
                never.set()
            await run

    async def test_unproven_host_is_not_starved_by_proven_hosts(self, fake):
        busy = [_sub(f"https://ok{i % 2}.example/{i}") for i in range(40)]
        mgr = _manager(busy + [_sub(FCM)])
        mgr._proven_hosts = {"ok0.example", "ok1.example"}
        with patch.object(pm, "PUSH_CONCURRENCY", 1):
            await mgr.notify_matching_subscriptions([_event()])
        assert fake.sent[0] == (FCM, "live-1")

    async def test_host_that_stops_answering_loses_its_slots(self, monkeypatch):
        """It answers once, then never again: other hosts and the thread count are safe."""
        never, lock, calls, sent = threading.Event(), threading.Lock(), [], []

        def send(subscription_info, data, **_):
            endpoint, alert = subscription_info["endpoint"], json.loads(data)["alertId"]
            if "once" in endpoint and alert != "a":
                with lock:
                    calls.append(endpoint)
                never.wait(DEADLINE)
            sent.append((endpoint, alert))

        healthy = [f"https://ok.example/{i}" for i in range(20)]
        mgr = _manager([_sub(f"https://once.example/{i}") for i in range(20)]
                       + [_sub(e) for e in healthy])
        events = [_event("a")]
        with patch(WEBPUSH, send):
            await mgr.notify_matching_subscriptions(events)
            assert "once.example" in mgr._proven_hosts
            _give_up_only_on(monkeypatch, mgr, "once")
            run = None
            try:
                for alert in "bcd":
                    events = events + [_event(alert)]
                    task = asyncio.create_task(mgr.notify_matching_subscriptions(events))
                    run = run or task
                    await _until(lambda a=alert: {(e, a) for e in healthy} <= set(sent))
                    await _until(lambda: not mgr._slots)
                assert len(calls) <= pm.PUSH_HOST_LIMIT
                assert "once.example" not in mgr._proven_hosts
            finally:
                await mgr.notify_matching_subscriptions([])
                never.set()
            await run

    async def test_total_limit_for_sends_that_do_not_end(self, caplog, monkeypatch):
        never, lock, calls, sent = threading.Event(), threading.Lock(), [], []

        def send(subscription_info, data, **_):
            endpoint = subscription_info["endpoint"]
            if "dead" in endpoint:
                with lock:
                    calls.append(endpoint)
                never.wait(DEADLINE)
            sent.append((endpoint, json.loads(data)["alertId"]))

        mgr = _manager([_sub(f"https://dead{i}.example/x") for i in range(30)] + [_sub(FCM)])
        mgr._host_answered("fcm.googleapis.com")
        _give_up_only_on(monkeypatch, mgr, "dead")
        limit = 6
        with patch(WEBPUSH, send), patch.object(pm, "PUSH_STUCK_TOTAL_LIMIT", limit):
            run = asyncio.create_task(mgr.notify_matching_subscriptions([_event("a")]))
            try:
                await _until(lambda: mgr._stuck.total() >= limit and not mgr._slots)
                before = mgr._stuck.total()
                await _until(lambda: len(calls) == before)  # a given-up thread can start late
                mgr._proven_hosts.clear()  # answered before, then had one timeout
                await mgr.notify_matching_subscriptions([_event("a"), _event("b")])
                await _until(lambda: (FCM, "b") in sent and not mgr._slots)
                assert len(calls) == mgr._stuck.total() == before < limit + pm.PUSH_UNPROVEN_TOTAL_LIMIT
                assert caplog.text.count("PUSH_STUCK_LIMIT") == 1
            finally:
                await mgr.notify_matching_subscriptions([])
                never.set()
            await run

    async def test_thread_that_cannot_start_fails_only_that_phone(self, fake, caplog):
        mgr = _manager([_sub(FCM), _sub(APPLE)])
        start, failures = threading.Thread.start, [RuntimeError("can't start new thread")]

        def failing_start(thread):
            if thread.name == "push" and failures:
                raise failures.pop()
            start(thread)

        with patch.object(threading.Thread, "start", failing_start):
            await mgr.notify_matching_subscriptions([_event()])
        assert len(fake.sent) == 1
        assert "PUSH_SEND_FAIL" in caplog.text and "PUSH_WORKER_FAIL" not in caplog.text
        assert not mgr._slots
        await mgr.notify_matching_subscriptions([_event()])
        assert sorted(fake.sent) == [(FCM, "live-1"), (APPLE, "live-1")]

    async def test_waiting_for_a_stuck_host_stops_when_the_events_end(self, fake):
        fake.hold(FCM)
        mgr = _manager([_sub(FCM)])
        mgr._stuck["fcm.googleapis.com"] = pm.PUSH_STUCK_LIMIT
        run = asyncio.create_task(mgr.notify_matching_subscriptions([_event()]))
        await _until(lambda: mgr._queue)
        await mgr.notify_matching_subscriptions([])
        await asyncio.wait_for(run, DEADLINE)
        assert not fake.calls


INVALID_ENDPOINTS = [
    "https://two.example:81/x", "https://two.example:/x", "https://two.example/a b",
    "https://two.example/x\n", "https://two.example\t/x", " https://two.example/x",
    "https://two.example/\x7f", "https://tw\u00f6.example/x",
]
# Form of the endpoints that browsers give, with made-up tokens.
BROWSER_ENDPOINTS = {
    "https://fcm.googleapis.com/fcm/send/dX1_a-b:APA91bMade_Up-Token": "fcm.googleapis.com",
    "https://fcm.googleapis.com/wp/dX1_a-b:APA91bMade_Up-Token": "fcm.googleapis.com",
    "https://jmt17.google.com/fcm/send/dX1_a-b:APA91bMade_Up-Token": "jmt17.google.com",
    "https://updates.push.services.mozilla.com/wpush/v2/gAAAAABmade_up-token=":
        "updates.push.services.mozilla.com",
    "https://web.push.apple.com/QMadeUp_Token-123": "web.push.apple.com",
    "https://wns2-par02p.notify.windows.com/w/?token=BQYAAAmade%2bup%3d":
        "wns2-par02p.notify.windows.com",
}


class TestEndpointHost:
    @pytest.mark.parametrize("endpoint, host", BROWSER_ENDPOINTS.items())
    def test_browser_endpoints_are_accepted(self, endpoint, host):
        assert pm._endpoint_host(endpoint) == host

    @pytest.mark.parametrize("endpoint", [
        *BROWSER_ENDPOINTS, "https://two.example:443/x", "https://TWO.example/x",
        "https://two.example?x", "https://two.example#x", "https://two.example",
        "https://10.0.0.1/x",
    ])
    def test_counted_host_is_the_host_that_requests_connects_to(self, endpoint):
        seen = []

        def connect(address, *_, **__):
            seen.append(address)
            raise OSError("no network in tests")

        session = requests.Session()
        session.trust_env = False
        with patch("urllib3.util.connection.create_connection", connect):
            with pytest.raises(requests.ConnectionError):
                session.post(endpoint, data=b"1", timeout=1)
        assert seen == [(pm._endpoint_host(endpoint), 443)]

    def test_each_character_is_allowed_only_where_browsers_use_it(self):
        letters = set(string.ascii_letters + string.digits)
        every = [chr(code) for code in range(256)]
        in_host = {c for c in every if pm._endpoint_host(f"https://two{c}example/x")}
        assert in_host == letters | set(".-/?#")
        in_path = {c for c in every if pm._endpoint_host(f"https://two.example/a{c}b")}
        assert in_path == letters | set(string.punctuation) - {"\\"}

    async def test_invalid_stored_rows_are_skipped(self, fake):
        rows = [_sub(e) for e in INVALID_ENDPOINTS] + [_sub("https://two.example/ok")]
        mgr = _manager(rows)
        await mgr.notify_matching_subscriptions([_event()])
        assert fake.sent == [("https://two.example/ok", "live-1")]
        assert list(mgr._phones) == ["https://two.example/ok"]
        assert not mgr._stuck and not mgr._slots


class TestBadData:
    async def test_malformed_row_does_not_stop_the_others(self, fake, caplog):
        mgr = _manager([])
        rows = [_sub(FCM), _sub({"a": 1}), None, _sub(APPLE)]
        mgr.db.list_push_subscriptions.side_effect = None
        mgr.db.list_push_subscriptions.return_value = rows
        await mgr.notify_matching_subscriptions([_event()])
        assert sorted(fake.sent) == [(FCM, "live-1"), (APPLE, "live-1")]
        assert "PUSH_SUB_SKIPPED: 2 malformed" in caplog.text

    @pytest.mark.parametrize("endpoint", [
        {"a": 1}, ["https://push.example/x"], 5, "", "push.example/x", "http://push.example/x",
        "https://", "https://[bad/x", *INVALID_ENDPOINTS,
    ])
    async def test_malformed_endpoint_is_refused_before_the_database(self, endpoint):
        db = MagicMock()
        for name in ("get_push_subscription", "upsert_push_subscription", "verify_push_client"):
            setattr(db, name, AsyncMock())
        mgr = PushManager(db)
        mgr._vapid_ready = True
        ok, err, _ = await mgr.upsert_subscription(
            {"subscription": {"endpoint": endpoint, "keys": {"p256dh": "a", "auth": "b"}}})
        assert (ok, err) == (False, "Invalid subscription")
        db.get_push_subscription.assert_not_awaited()
        db.upsert_push_subscription.assert_not_awaited()

    @pytest.mark.parametrize("endpoint, token", [({"a": 1}, "token"), (FCM, {"a": 1})])
    async def test_update_and_delete_refuse_values_that_are_not_text(self, endpoint, token):
        mgr = _manager([_sub(FCM)])
        mgr.db.verify_push_client = AsyncMock(return_value=True)
        assert await mgr.update_location(endpoint, 1, 2, token) == "unauthorized"
        assert await mgr.delete_subscription(endpoint, token) is False
        mgr.db.verify_push_client.assert_not_awaited()

    async def test_broken_last_notified_costs_nobody_an_alert(self, fake):
        subs = [_sub(FCM), _sub("https://ok.example/1", last_notified="x"), _sub(APPLE)]
        mgr = _manager(subs)
        await mgr.notify_matching_subscriptions([_event("a")])
        await mgr.notify_matching_subscriptions([_event("a"), _event("b")])
        assert sorted(fake.sent) == sorted((s["endpoint"], a) for s in subs for a in "ab")


class TestWorkerFailure:
    async def test_error_for_one_phone_skips_only_that_phone(self, fake, caplog):
        mgr = _manager([_sub(FCM), _sub("https://bad.example/1"), _sub(APPLE)])
        choose = mgr._choose_message

        def failing(phone):
            if "bad" in phone.sub["endpoint"]:
                raise TypeError("x")
            return choose(phone)

        mgr._choose_message = failing
        await mgr.notify_matching_subscriptions([_event("a")])
        await mgr.notify_matching_subscriptions([_event("a"), _event("b")])
        assert sorted(fake.sent) == sorted((e, a) for e in (FCM, APPLE) for a in "ab")
        assert "PUSH_SUB_FAIL: host=bad.example TypeError" in caplog.text

    @pytest.mark.parametrize("broadcast_while_ending", [True, False])
    async def test_crashed_worker_leaves_no_phone_blocked(
        self, fake, caplog, broadcast_while_ending
    ):
        endpoints = [f"https://h{i}.example/x" for i in range(4)]
        mgr = _manager([_sub(e) for e in endpoints])
        next_phone, later = mgr._next_phone, []
        new_state = [_event("a"), _event("b")]

        def crash_after_two():
            if len(mgr._slots) == 2:  # two sends created, none started yet
                mgr._next_phone = next_phone
                if broadcast_while_ending:
                    later.append(asyncio.create_task(mgr.notify_matching_subscriptions(new_state)))
                raise RuntimeError("x")
            return next_phone()

        mgr._next_phone = crash_after_two
        await mgr.notify_matching_subscriptions([_event("a")])
        if broadcast_while_ending:
            await later[0]
        else:
            await mgr.notify_matching_subscriptions(new_state)
        assert not mgr._slots
        assert sorted(fake.sent) == sorted((e, a) for e in endpoints for a in "ab")
        assert "PUSH_WORKER_FAIL: RuntimeError" in caplog.text


class TestFirstRead:
    """No list yet: the read must go on until it works, or the events end."""

    @pytest.fixture(autouse=True)
    def short_times(self):
        with patch.object(pm, "PUSH_FIRST_READ_RETRY_SECONDS", 0.01):
            yield

    @staticmethod
    def _fail_reads(mgr, times):
        good, left = mgr.db.list_push_subscriptions.side_effect, [None] * times

        async def read():
            if left:
                left.pop()
                raise RuntimeError("db down")
            return await good()

        mgr.db.list_push_subscriptions.side_effect = read

    async def test_failed_first_read_is_tried_again_without_a_new_broadcast(self, fake):
        mgr = _manager([_sub(FCM), _sub(APPLE)])
        self._fail_reads(mgr, 3)
        await asyncio.wait_for(mgr.notify_matching_subscriptions([_event()]), DEADLINE)
        assert sorted(fake.sent) == [(FCM, "live-1"), (APPLE, "live-1")]

    async def test_slow_first_read_gets_more_time(self, fake):
        mgr = _manager([_sub(FCM)])
        good = mgr.db.list_push_subscriptions.side_effect

        async def slow():
            await asyncio.sleep(0.05)
            return await good()

        mgr.db.list_push_subscriptions.side_effect = slow
        with patch.object(pm, "PUSH_DB_TIMEOUT_SECONDS", 0.01):
            await mgr.notify_matching_subscriptions([_event()])
        assert fake.sent == [(FCM, "live-1")]
        assert mgr.db.list_push_subscriptions.await_count == 1

    async def test_phone_known_before_the_first_read_is_not_taken_for_the_list(self, fake):
        mgr = _manager([_sub(FCM), _sub(APPLE)])
        mgr.db.get_push_subscription = AsyncMock(return_value=None)
        mgr.db.upsert_push_subscription = AsyncMock()
        ok, _, _ = await mgr.upsert_subscription(
            {"subscription": {"endpoint": FCM, "keys": {"p256dh": "a", "auth": "b"}}})
        assert ok
        self._fail_reads(mgr, 1)
        await asyncio.wait_for(mgr.notify_matching_subscriptions([_event()]), DEADLINE)
        assert sorted(fake.sent) == [(FCM, "live-1"), (APPLE, "live-1")]

    async def test_phone_deleted_during_a_read_stays_deleted(self, fake):
        mgr = _manager([_sub(FCM), _sub(APPLE)])
        mgr.db.verify_push_client = AsyncMock(return_value=True)
        good, reading, go_on = mgr.db.list_push_subscriptions.side_effect, asyncio.Event(), asyncio.Event()

        async def read():
            rows = await good()
            reading.set()
            await go_on.wait()
            return rows

        mgr.db.list_push_subscriptions.side_effect = read
        run = asyncio.create_task(mgr.notify_matching_subscriptions([_event()]))
        await reading.wait()
        assert await mgr.delete_subscription(FCM, "token")
        go_on.set()
        await run
        assert fake.sent == [(APPLE, "live-1")]


class TestSubscriberListFallback:
    @pytest.mark.parametrize("hang", [True, False])
    async def test_last_good_list_is_used_without_deleted_phones(self, fake, hang, caplog):
        gone = "https://gone.example/x"
        mgr = _manager([_sub(FCM), _sub(APPLE), _sub(gone)])
        mgr.db.verify_push_client = AsyncMock(return_value=True)
        await mgr.notify_matching_subscriptions([_event("a")])
        assert await mgr.delete_subscription(gone, "token")

        async def broken_read():
            if hang:
                await asyncio.Event().wait()
            raise RuntimeError("db down")

        mgr.db.list_push_subscriptions.side_effect = broken_read
        with patch.object(pm, "PUSH_DB_TIMEOUT_SECONDS", 0.01):
            await asyncio.wait_for(
                mgr.notify_matching_subscriptions([_event("a"), _event("b")]), DEADLINE)
        assert sorted(s for s in fake.sent if s[1] == "b") == [(FCM, "b"), (APPLE, "b")]
        assert len(fake.sent) == 5  # "a" three times, "b" twice: nothing repeated
        assert "PUSH_SUBS_FALLBACK" in caplog.text

    async def test_no_list_at_all_is_logged_and_ends_with_the_events(self, fake, caplog):
        mgr = _manager([_sub(FCM)])
        mgr.db.list_push_subscriptions.side_effect = RuntimeError("db down")
        with patch.object(pm, "PUSH_FIRST_READ_RETRY_SECONDS", 0.01):
            run = asyncio.create_task(mgr.notify_matching_subscriptions([_event()]))
            await _until(lambda: caplog.text.count("PUSH_SUBS_READ_FAIL") >= 2)
            await mgr.notify_matching_subscriptions([])
            await asyncio.wait_for(run, DEADLINE)
        assert not fake.sent

    async def test_changed_location_is_used_by_the_fallback(self, fake):
        mgr = _manager([_sub(FCM, scope="radius", location=[33.0, 35.5])])
        await mgr.notify_matching_subscriptions([_event()])
        mgr.db.verify_push_client = AsyncMock(return_value=True)
        mgr.db.update_push_location = AsyncMock(return_value=True)
        assert await mgr.update_location(FCM, 32.08, 34.78, "token") == "ok"
        mgr.db.list_push_subscriptions.side_effect = RuntimeError("db down")
        await mgr.notify_matching_subscriptions([_event()])
        assert fake.sent == [(FCM, "live-1")]


class TestLogging:
    async def test_one_summary_line_without_secret_urls(self, fake, caplog):
        caplog.set_level(logging.INFO, logger="IronSightPush")
        gone, ok = "https://gone.example/SECRET-TOKEN-X", "https://ok.example/SECRET-TOKEN-Y"
        fake.errors = {
            # requests puts the URL path in its error text; a push host may echo it too.
            FCM: [ConnectionError(f"Max retries exceeded with url: {FCM}")],
            APPLE: [_http_error(403, f'{{"reason":"BadJwtToken"}} {APPLE}')],
            gone: [_http_error(410)],
        }
        await _manager([_sub(e) for e in (FCM, APPLE, gone, ok)]).notify_matching_subscriptions(
            [_event()])
        lines = [r.getMessage() for r in caplog.records]
        summary = [m for m in lines if m.startswith("PUSH_FANOUT:")]
        assert len(summary) == 1
        assert "subscribers=4 sent=1 failed=2 removed=1" in summary[0]
        text = "\n".join(lines)
        assert "SECRET-TOKEN" not in text
        assert "fcm.googleapis.com" in text and "BadJwtToken" in text


class TestBroadcast:
    """_broadcast_multi_alert: push runs in the background, Telegram always runs."""

    @pytest.fixture
    def broadcast(self):
        events = [_event("real"), _event("sim", is_simulation=True)]
        telegram = MagicMock()

        async def run(push_manager, shown=events):
            with patch.object(main_module, "build_merged_payloads", AsyncMock(return_value=shown)):
                await asyncio.wait_for(main_module._broadcast_multi_alert(
                    MagicMock(broadcast=AsyncMock()), EventStore(), None, push_manager, telegram,
                ), DEADLINE)

        run.telegram = telegram
        return run

    async def test_returns_while_the_fan_out_is_still_running(self, broadcast):
        release, finished = asyncio.Event(), []

        async def slow(events, active_events):
            await release.wait()
            finished.extend(e["id"] for e in events)

        await broadcast(MagicMock(notify_matching_subscriptions=slow))
        assert finished == []
        broadcast.telegram.schedule_notify_events_if_kfar_kama.assert_called_once()
        assert len(main_module._push_tasks) == 1  # strong reference while it runs

        release.set()
        await main_module._drain_push_tasks(MagicMock())
        assert finished == ["real"]  # the simulation event was left out
        assert not main_module._push_tasks

    async def test_push_failure_is_logged_and_telegram_still_runs(self, broadcast, caplog):
        failing = MagicMock(notify_matching_subscriptions=AsyncMock(side_effect=RuntimeError("db")))
        await broadcast(failing)
        await main_module._drain_push_tasks(failing)
        broadcast.telegram.schedule_notify_events_if_kfar_kama.assert_called_once()
        assert "PUSH_FANOUT_FAIL" in caplog.text

    async def test_manager_is_told_when_no_event_is_left(self, broadcast):
        manager = MagicMock(notify_matching_subscriptions=AsyncMock())
        await broadcast(manager, shown=[])
        await main_module._drain_push_tasks(manager)
        assert manager.notify_matching_subscriptions.await_args.args[0] == []

    async def test_shutdown_does_not_wait_for_a_send_that_does_not_end(
        self, broadcast, fake
    ):
        gate = fake.hold(FCM)
        mgr = _manager([_sub(FCM)])
        await broadcast(mgr)
        await _until(fake.started[FCM].is_set)
        await asyncio.wait_for(main_module._drain_push_tasks(mgr, timeout=0.05), DEADLINE / 2)
        assert not gate.is_set()  # shutdown did not wait for the thread
        assert not main_module._push_tasks and not mgr._tasks
        threads = [t for t in threading.enumerate() if t.name == "push"]
        assert threads and all(t.daemon for t in threads)  # they do not hold up the exit
        await mgr.notify_matching_subscriptions([_event("later")])
        assert len(fake.calls) == 1
