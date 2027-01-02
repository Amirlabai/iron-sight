"""Push fan-out: delivery options, concurrency, overlapping fan-outs, and isolation from polling."""

import asyncio
import base64
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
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
            assert self.gates[endpoint].wait(5), "gate was never opened"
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


async def _until(condition, timeout=3):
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
                all_ten.wait(2)
            finally:
                with lock:
                    running -= 1

        mgr = _manager([_sub(f"https://push.example/{i}") for i in range(20)])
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


class TestOverlappingFanOuts:
    async def test_same_event_is_sent_once(self, fake):
        gate = fake.hold(FCM)
        mgr = _manager([_sub(FCM), _sub(APPLE)])
        first = asyncio.create_task(mgr.notify_matching_subscriptions([_event()]))
        await _until(fake.started[FCM].is_set)
        second = asyncio.create_task(mgr.notify_matching_subscriptions([_event()]))
        await asyncio.sleep(0.05)
        gate.set()
        await asyncio.gather(first, second)
        assert sorted(fake.sent) == [(FCM, "live-1"), (APPLE, "live-1")]

    async def test_new_event_does_not_wait_for_the_running_fan_out(self, fake):
        gate = fake.hold(FCM)
        mgr = _manager([_sub(FCM), _sub(APPLE)])
        first = asyncio.create_task(mgr.notify_matching_subscriptions([_event("a")]))
        await _until(fake.started[FCM].is_set)
        second = asyncio.create_task(
            mgr.notify_matching_subscriptions([_event("a"), _event("b")]))
        await _until(lambda: (APPLE, "b") in fake.sent)
        assert not first.done()
        gate.set()
        await asyncio.gather(first, second)
        assert sorted(fake.sent) == [(FCM, "a"), (FCM, "b"), (APPLE, "a"), (APPLE, "b")]

    async def test_second_fan_out_sends_when_the_first_one_fails(self, fake):
        """A subscriber skipped because "already being sent" would lose the alert here."""
        gate = fake.hold(FCM)
        fake.errors[FCM] = [ConnectionError("boom")]
        mgr = _manager([_sub(FCM)])
        first = asyncio.create_task(mgr.notify_matching_subscriptions([_event()]))
        await _until(fake.started[FCM].is_set)
        second = asyncio.create_task(mgr.notify_matching_subscriptions([_event()]))
        await asyncio.sleep(0.05)
        gate.set()
        await asyncio.gather(first, second)
        assert fake.sent == [(FCM, "live-1")]

    async def test_older_fan_out_does_not_forget_what_a_newer_one_sent(self, fake):
        """The older one only knows alert "a"; its cleanup must keep the record of "b"."""
        mgr = _manager([_sub(FCM)])
        real_list = mgr.db.list_push_subscriptions.side_effect
        release = asyncio.Event()

        async def slow_list():
            rows = await real_list()
            await release.wait()
            return rows

        mgr.db.list_push_subscriptions.side_effect = slow_list
        older = asyncio.create_task(mgr.notify_matching_subscriptions([_event("a")]))
        await asyncio.sleep(0)
        mgr.db.list_push_subscriptions.side_effect = real_list
        await mgr.notify_matching_subscriptions([_event("b")])
        release.set()
        await older
        await mgr.notify_matching_subscriptions([_event("a"), _event("b")])
        assert sorted(fake.sent) == [(FCM, "a"), (FCM, "b")]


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

        async def run(push_manager):
            with patch.object(main_module, "build_merged_payloads", AsyncMock(return_value=events)):
                await asyncio.wait_for(main_module._broadcast_multi_alert(
                    MagicMock(broadcast=AsyncMock()), EventStore(), None, push_manager, telegram,
                ), 1)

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
        await main_module._drain_push_tasks()
        assert finished == ["real"]  # the simulation event was left out
        assert not main_module._push_tasks

    async def test_push_failure_is_logged_and_telegram_still_runs(self, broadcast, caplog):
        failing = MagicMock(notify_matching_subscriptions=AsyncMock(side_effect=RuntimeError("db")))
        await broadcast(failing)
        await main_module._drain_push_tasks()
        broadcast.telegram.schedule_notify_events_if_kfar_kama.assert_called_once()
        assert "PUSH_FANOUT_FAIL" in caplog.text

    async def test_shutdown_cancels_a_fan_out_that_does_not_end(self, broadcast):
        cancelled = asyncio.Event()

        async def stuck(events, active_events):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

        await broadcast(MagicMock(notify_matching_subscriptions=stuck))
        await asyncio.wait_for(main_module._drain_push_tasks(timeout=0.05), 1)
        assert cancelled.is_set()
        assert not main_module._push_tasks
