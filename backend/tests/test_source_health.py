"""The server must say so when its alert source is not healthy, and must never turn
a failed read or a failed ingest into "no alerts".

Drives the real main loop, WebSocketManager, ingest, store and Telegram source. Faked:
the network, the database, the threat analysis and the clock."""

import asyncio
import html
import json
import time
from collections import namedtuple
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

import src.core.relay_ingest as ingest_module
import src.main as main_module
from src.api.ws_manager import WebSocketManager
from src.core.event_store import EventStore
from src.services.telegram_source import TelegramAlertSource

OPERATIONAL, DEGRADED = "OPERATIONAL", "DEGRADED"
RELAY = "http://relay.invalid/alerts?token=hidden"
POLL_SECONDS = 5
COORDS = {"ניר עוז": [31.3, 34.4], "נחל עוז": [31.31, 34.41], "זרעית": [33.1, 35.3], "אילת": [29.5, 34.9]}

BROKEN_PAGES = {
    "no post blocks": "<html><body>Please wait</body></html>",
    "changed text class": None,  # made from a good page in _broken_page
    "error page": '{"ok":false,"error":"Too Many Requests"}',
    "consent page": "<html><form action='/consent'><button>Accept</button></form></html>",
}


def _relay_alert(alert_id, city="ניר עוז"):
    return {"id": alert_id, "type": "missiles", "cities": [city], "instructions": ""}


def _alert_text(city):
    return f"🚨 ירי רקטות וטילים (2/1/2027) 16:00\n\nאזור בדיקה\n{city}\n\nהיכנסו למרחב המוגן"


def _clear_text(city):
    return f"✅ עדכון (2/1/2027) 16:05\n\nהאירוע הסתיים\nטקסט\n\nאזור בדיקה\n{city}"


def _page(*posts):
    """A t.me/s page. Each post is (id, text, age in seconds)."""
    now = datetime.now(timezone.utc)
    return "".join(
        f'<div class="tgme_widget_message" data-post="PikudHaOref_all/{pid}">'
        f'<div class="tgme_widget_message_text js-message_text" dir="auto">'
        f'{html.escape(text, quote=False).replace(chr(10), "<br/>")}</div>'
        f'<time datetime="{(now - timedelta(seconds=age)).isoformat()}"></time></div>'
        for pid, text, age in posts
    )


def _broken_page(name):
    good = _page((100, _alert_text("אילת"), 10))
    return BROKEN_PAGES[name] or good.replace("tgme_widget_message_text", "tg_text")


OLD = (100, _alert_text("אילת"), 7200)
Run = namedtuple("Run", "sent ws clock")


class _Response:
    request_info, history = None, ()

    def __init__(self, step):
        self.step = step

    async def __aenter__(self):
        if isinstance(self.step, BaseException):
            raise self.step
        self.status, self.body = self.step if isinstance(self.step, tuple) else (200, self.step)
        return self

    async def __aexit__(self, *_exc):
        return False

    async def text(self):
        return self.body


async def _run(monkeypatch, steps, source="telegram", relay_url=RELAY, bad=None, on_poll=None,
               build=None, polls=60):
    """Run main() until `steps` (one page, body or error for each request) are used up."""
    clock = {"now": time.time()}
    monkeypatch.setattr(time, "time", lambda: clock["now"])
    sent, steps = [], iter(steps)
    created = []

    class Manager(WebSocketManager):
        def __init__(self, *args):
            super().__init__(*args)
            created.append(self)

        async def start(self):
            sent.append((await _health(self))["status"])

        async def stop(self):
            pass

        async def _send_to_all(self, data):
            if data["type"] == "multi_alert":
                sent.append([e["id"] for e in data["events"]])
            else:
                sent.append(data.get("status") or data["type"])

    class Session:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        def get(self, *_args, **_kwargs):
            step = next(steps, None)
            if step is None:
                raise asyncio.CancelledError
            return _Response(step)

    class Processor:
        def __init__(self, _engine):
            pass

        async def process(self, a_type, cities, **_kwargs):
            if bad and bad(cities):
                raise ValueError("bad alert")
            return {
                "title": "x", "category": a_type, "clusters": [], "trajectories": [],
                "center": COORDS[cities[0]],
                "all_cities": [{"name": c, "coords": COORDS[c]} for c in cities],
            }

    async def build_list(active_events, *_args, **_kwargs):
        if build:
            build()
        return [{"id": i} for i, ev in active_events.items() if ev["end_time"] is None]

    count = {"polls": 0}

    async def sleep(seconds):
        assert seconds == main_module.POLL_INTERVAL
        clock["now"] += POLL_SECONDS
        count["polls"] += 1
        if on_poll:
            await on_poll(created[0])
        if count["polls"] >= polls:
            raise asyncio.CancelledError

    db = MagicMock(
        ensure_push_indexes=AsyncMock(), log_event=AsyncMock(), save_alert=AsyncMock(),
        get_archived_alert_ids=AsyncMock(return_value=set()),
        get_consolidated_history_page=AsyncMock(return_value=([], False)),
    )
    fakes = {
        "MongoManager": lambda: db,
        "LamasDataManager": lambda: MagicMock(load=AsyncMock(), areas={}, city_map={}),
        "TrackingEngine": lambda *_args: MagicMock(),
        "ThreatProcessor": Processor,
        "PushManager": lambda _db: MagicMock(notify_matching_subscriptions=AsyncMock()),
        "TelegramNotifier": lambda: MagicMock(
            close=AsyncMock(), notify_kfar_kama_terminated=AsyncMock()
        ),
        "WebSocketManager": Manager,
        "build_merged_payloads": build_list,
        "ALERT_SOURCE": source,
        "RELAY_URL": relay_url,
        "RELAY_AUTH_KEY": "secret-key",
        "TELEGRAM_POLL_SECONDS": POLL_SECONDS,
    }
    for name, fake in fakes.items():
        monkeypatch.setattr(main_module, name, fake)
    monkeypatch.setattr(aiohttp, "ClientSession", Session)
    fake_asyncio = MagicMock(wraps=asyncio, sleep=sleep, TimeoutError=asyncio.TimeoutError)
    monkeypatch.setattr(main_module, "asyncio", fake_asyncio)

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(main_module.main(), timeout=10)
    return Run(sent[1:], created[0], clock)


async def _health(manager):
    return json.loads((await manager.health_handler(None)).text)


# --- Relay mode


@pytest.mark.parametrize("error", [
    asyncio.TimeoutError(), aiohttp.ClientConnectionError("refused"), (200, "<html>"), (502, ""),
])
async def test_failed_relay_poll_sends_degraded_and_keeps_the_alert(monkeypatch, error):
    alerts = json.dumps([_relay_alert("a1")])
    run = await _run(monkeypatch, [alerts, error, alerts], source="relay")
    assert run.sent == [["a1"], OPERATIONAL, DEGRADED, OPERATIONAL]
    assert list(run.ws.active_events) == ["a1"]


async def test_first_relay_poll_fails_after_a_restart_no_empty_list(monkeypatch):
    run = await _run(monkeypatch, [asyncio.TimeoutError(), "[]"], source="relay")
    assert run.sent == [DEGRADED, [], OPERATIONAL]


async def test_exception_in_ingest_sends_degraded_and_the_loop_continues(monkeypatch):
    real = ingest_module.ingest_relay_batch
    fail = iter([True])

    async def ingest(*args, **kwargs):
        if next(fail, False):
            raise RuntimeError("ingest down")
        return await real(*args, **kwargs)

    monkeypatch.setattr(main_module, "ingest_relay_batch", ingest)
    alerts = json.dumps([_relay_alert("a1")])
    run = await _run(monkeypatch, [alerts, alerts], source="relay")
    assert run.sent == [DEGRADED, ["a1"], OPERATIONAL]


async def test_failed_list_broadcast_is_degraded_and_repeated(monkeypatch):
    """Otherwise the next poll sees no change and says OPERATIONAL without the alert."""
    fail = iter([True])

    def build():
        if next(fail, False):
            raise RuntimeError("bad list")

    alerts = json.dumps([_relay_alert("a1")])
    run = await _run(monkeypatch, [alerts, alerts], source="relay", build=build)
    assert run.sent == [DEGRADED, ["a1"], OPERATIONAL]


async def test_failing_health_broadcast_does_not_stop_the_loop(monkeypatch):
    real, fail = WebSocketManager.broadcast, iter([True])

    async def broadcast(self, data):
        if next(fail, False):
            raise RuntimeError("send failed")
        await real(self, data)

    monkeypatch.setattr(WebSocketManager, "broadcast", broadcast)
    run = await _run(monkeypatch, ["[]", "[]"], source="relay")
    assert run.sent == [[], OPERATIONAL]


async def test_failing_lifecycle_does_not_stop_the_reading(monkeypatch):
    monkeypatch.setattr(
        main_module, "maintain_lifecycle", AsyncMock(side_effect=RuntimeError("purge failed"))
    )
    run = await _run(monkeypatch, [json.dumps([_relay_alert("a1")])], source="relay")
    assert run.sent == [["a1"], OPERATIONAL]


async def test_no_source_configured_is_degraded_at_every_poll(monkeypatch):
    run = await _run(monkeypatch, [], source="relay", relay_url=None, polls=3)
    assert run.sent == [DEGRADED] * 3
    body = await _health(run.ws)
    assert (body["status"], body["source"], body["last_good_fetch"]) == (DEGRADED, "none", None)


# --- Telegram mode


@pytest.mark.parametrize("name", BROKEN_PAGES)
async def test_page_without_posts_after_a_restart_releases_no_empty_list(monkeypatch, name):
    """The restore is not lost: the alert of 10 minutes ago arrives with the first real page."""
    good = _page(OLD, (101, _alert_text("ניר עוז"), 600))
    run = await _run(monkeypatch, [_broken_page(name)] * 2 + [good])
    assert run.sent == [DEGRADED, DEGRADED, ["tg-101"], OPERATIONAL]


@pytest.mark.parametrize("name", BROKEN_PAGES)
async def test_pages_without_posts_keep_the_alert_and_the_baseline(monkeypatch, name):
    alert = (101, _alert_text("ניר עוז"), 0)
    steps = [
        _page(OLD), _page(OLD, alert), *[_broken_page(name)] * 8, _page(OLD, alert),
        _page(OLD, alert, (102, _alert_text("זרעית"), 0)),
    ]
    run = await _run(monkeypatch, steps)
    # Healthy for 30 s after the last good page; then DEGRADED. 101 is not sent as new again,
    # and 102 is not skipped.
    assert run.sent == [
        [], OPERATIONAL, ["tg-101"], OPERATIONAL, *[OPERATIONAL] * 6, *[DEGRADED] * 2,
        OPERATIONAL, ["tg-101", "tg-102"], OPERATIONAL,
    ]


async def test_page_without_posts_does_not_touch_the_source_state():
    source = TelegramAlertSource("x", poll_seconds=0, restore_window=1200)
    pages = iter([_page(OLD), _page(OLD, (101, _alert_text("ניר עוז"), 0)), "", _page(OLD)])
    session = MagicMock(get=lambda *_args, **_kwargs: _Response(next(pages)))
    await source.poll(session)
    assert [a["id"] for a in await source.poll(session)] == ["tg-101"]
    last_ok = source.last_ok
    assert [a["id"] for a in await source.poll(session)] == ["tg-101"]
    assert (source.last_id, source.last_ok) == (101, last_ok)
    assert "no recognisable posts" in source.last_error


async def test_empty_page_in_a_burst_gap_or_restore_is_tried_again():
    """An empty second page would silently lose the posts that it should have shown."""
    source = TelegramAlertSource("x", poll_seconds=0, restore_window=1200)
    recent = _page((110, _alert_text("ניר עוז"), 60))
    burst = _page((115, _alert_text("אילת"), 0))
    gap = _page(*[(i, _alert_text("זרעית"), 0) for i in range(111, 115)])
    pages = iter([recent, "", recent, _page(OLD), burst, "", burst, gap])
    session = MagicMock(get=lambda *_args, **_kwargs: _Response(next(pages)))
    assert await source.poll(session) == [] and source.last_id is None
    assert [a["id"] for a in await source.poll(session)] == ["tg-110"]
    assert await source.poll(session) == [] and source.last_id == 110
    assert len(await source.poll(session)) == 5


async def test_small_channel_without_older_posts_is_healthy():
    source = TelegramAlertSource("x", poll_seconds=0, restore_window=1200)
    pages = iter([_page((3, _alert_text("ניר עוז"), 60)), ""])
    session = MagicMock(get=lambda *_args, **_kwargs: _Response(next(pages)))
    assert [a["id"] for a in await source.poll(session)] == ["tg-3"]
    assert source.healthy


async def test_exception_from_the_telegram_poll_sends_degraded(monkeypatch):
    real, fail = TelegramAlertSource.poll, iter([True])

    async def poll(self, session):
        if next(fail, False):
            raise RuntimeError("poll failed")
        return await real(self, session)

    monkeypatch.setattr(TelegramAlertSource, "poll", poll)
    run = await _run(monkeypatch, [_page(OLD)])
    assert run.sent == [DEGRADED, [], OPERATIONAL]


# --- One bad alert


RESTORE = _page(OLD, (101, _alert_text("ניר עוז"), 600), (102, _alert_text("זרעית"), 500))


async def test_one_bad_restored_alert_does_not_lose_the_good_one(monkeypatch):
    run = await _run(monkeypatch, [RESTORE] * 4, bad=lambda cities: "ניר עוז" in cities)
    assert run.sent == [["tg-102"]] + [DEGRADED] * 4  # no rebroadcast at each poll


async def test_bad_restored_alert_is_tried_again(monkeypatch):
    """The source serves it only once, and an empty list would clear it on the dashboards."""
    tries = []

    def bad(cities):
        tries.append(cities)
        return len(tries) <= 2

    page = _page(OLD, (101, _alert_text("ניר עוז"), 600))
    run = await _run(monkeypatch, [page] * 4, bad=bad)
    assert run.sent == [DEGRADED, DEGRADED, ["tg-101"], OPERATIONAL, OPERATIONAL]


async def test_ended_alert_does_not_release_an_empty_list_while_another_is_missing(monkeypatch):
    """Also not when the ended alert is purged, 10 seconds later."""
    page = _page(
        OLD, (101, _alert_text("ניר עוז"), 600), (102, _alert_text("זרעית"), 500),
        (103, _clear_text("זרעית"), 400),
    )
    run = await _run(monkeypatch, [page] * 6, bad=lambda cities: "ניר עוז" in cities)
    assert run.sent == [DEGRADED] * 6


async def test_bad_alert_is_dropped_when_it_is_too_old_to_be_active(monkeypatch):
    page = _page(OLD, (101, _alert_text("ניר עוז"), 1190))
    run = await _run(monkeypatch, [page] * 5, bad=lambda _cities: True)
    assert run.sent[0] == DEGRADED and run.sent[-3:] == [[], OPERATIONAL, OPERATIONAL]


async def test_all_clear_applies_to_an_alert_that_is_still_tried_again(monkeypatch):
    page = _page(OLD, (101, _alert_text("ניר עוז"), 600))
    cleared = _page(OLD, (101, _alert_text("ניר עוז"), 600), (102, _clear_text("ניר עוז"), 0))
    run = await _run(monkeypatch, [page, cleared, cleared], bad=lambda _cities: True)
    assert run.sent[0] == DEGRADED and run.sent[-1] == OPERATIONAL
    assert not run.ws.active_events


async def test_failed_restore_batch_is_not_lost(monkeypatch):
    """The batch fails as a whole; the next OPERATIONAL must not say that nothing is active."""
    real, fail = ingest_module.ingest_relay_batch, iter([True])

    async def ingest(*args, **kwargs):
        if next(fail, False):
            raise RuntimeError("ingest down")
        return await real(*args, **kwargs)

    monkeypatch.setattr(main_module, "ingest_relay_batch", ingest)
    run = await _run(monkeypatch, [RESTORE] * 2)
    assert run.sent == [DEGRADED, ["tg-101", "tg-102"], OPERATIONAL]


async def test_bad_live_alert_recovers_after_the_source_stops_serving_it(monkeypatch):
    page = _page(OLD, (101, _alert_text("ניר עוז"), 0))
    run = await _run(monkeypatch, [_page(OLD)] + [page] * 20, bad=lambda _cities: True)
    assert run.sent == [[], OPERATIONAL] + [DEGRADED] * 18 + [OPERATIONAL] * 2


async def test_half_registered_alert_is_broadcast(monkeypatch):
    """The second alert is stored, then the analysis of both together fails once."""
    fail = iter([True])
    page = _page(OLD, (101, _alert_text("ניר עוז"), 0), (102, _alert_text("נחל עוז"), 0))
    run = await _run(
        monkeypatch, [_page(OLD), page, page],
        bad=lambda cities: len(cities) == 2 and next(fail, False),
    )
    assert run.sent == [[], OPERATIONAL, ["tg-101", "tg-102"], DEGRADED, OPERATIONAL]


async def test_end_of_a_live_alert_is_notified_while_a_restored_one_is_tried_again():
    async def process(a_type, cities, **_kwargs):
        if "זרעית" in cities:
            raise ValueError("bad alert")
        return {"category": a_type, "all_cities": [{"name": c, "coords": COORDS[c]} for c in cities]}

    notifier = MagicMock(notify_kfar_kama_terminated=AsyncMock())
    db = MagicMock(log_event=AsyncMock(), get_archived_alert_ids=AsyncMock(return_value=set()))
    clear = {
        "id": "tg-3", "type": "newsFlash", "cities": [], "instructions": "האירוע הסתיים",
        "clearedCities": ["ניר עוז"],
    }
    batch = [
        dict(_relay_alert("tg-1", "זרעית"), restored=True, postedAt=900),
        _relay_alert("tg-2", "ניר עוז"), clear,
    ]
    failed = []
    store = EventStore()
    assert await ingest_module.ingest_relay_batch(
        store, batch, MagicMock(), MagicMock(process=process), db, notifier, 1000, failed=failed
    )
    assert failed == batch[:1]
    assert notifier.notify_kfar_kama_terminated.await_args.args[1] == "tg-2"


# --- GET /


async def test_health_endpoint_follows_the_source(monkeypatch):
    bodies = []

    async def on_poll(manager):
        bodies.append(await _health(manager))

    run = await _run(
        monkeypatch, ["[]", asyncio.TimeoutError()], source="relay", on_poll=on_poll
    )
    good, failed = bodies
    assert (good["status"], failed["status"]) == (OPERATIONAL, DEGRADED)
    assert good["source"] == failed["source"] == "relay"
    assert failed["last_good_fetch"] == good["last_good_fetch"]
    started = run.clock["now"] - 2 * POLL_SECONDS
    assert datetime.fromisoformat(good["last_good_fetch"]).timestamp() == pytest.approx(started)
    assert "relay.invalid" not in json.dumps(failed) and "secret" not in json.dumps(failed)


async def test_health_endpoint_is_always_http_200(monkeypatch):
    clock = {"now": 1_800_000_000.0}
    monkeypatch.setattr("src.api.ws_manager.time.time", lambda: clock["now"])
    manager = WebSocketManager(MagicMock(), engine=MagicMock(), version="1.2.3")
    async with TestClient(TestServer(manager.app)) as client:
        async def get():
            async with client.get("/") as response:
                assert response.status == 200
                return await response.json()

        body = await get()
        assert body["status"] == "STARTING" and body["last_good_fetch"] is None
        assert body["version"] == "1.2.3" and body["engine"] and body["timestamp"]

        manager.set_source_health(OPERATIONAL, "telegram", clock["now"])
        assert (await get())["status"] == OPERATIONAL
        manager.set_source_health(DEGRADED, "telegram", clock["now"])
        assert (await get())["status"] == DEGRADED

        manager.set_source_health(OPERATIONAL, "telegram", clock["now"])
        clock["now"] += 31  # the polling loop hangs
        assert (await get())["status"] == DEGRADED
