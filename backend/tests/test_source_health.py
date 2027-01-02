"""The server must say so when its alert source is not healthy, and must never turn
a failed read or a failed ingest into "no alerts".

Drives the real main loop, WebSocketManager, ingest, store and Telegram source. Faked:
the network, the database, the threat analysis and the clock."""

import asyncio
import html
import importlib.util
import json
import time
from collections import namedtuple
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

import src.core.relay_ingest as ingest_module
import src.main as main_module
from src.api.ws_manager import WebSocketManager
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
Run = namedtuple("Run", "sent ws clock db")


class _Response:
    request_info, history = MagicMock(), ()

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
               build=None, polls=300, save_posts=None):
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
        for _ in range(3):
            await asyncio.sleep(0)  # let the background tasks run

    db = MagicMock(
        ensure_push_indexes=AsyncMock(), log_event=AsyncMock(), save_alert=AsyncMock(),
        get_archived_alert_ids=AsyncMock(return_value=set()),
        get_consolidated_history_page=AsyncMock(return_value=([], False)),
        save_posts=save_posts or AsyncMock(),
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
    return Run(sent[1:], created[0], clock, db)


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


async def test_relay_entry_that_is_not_an_object_does_not_lose_the_others(monkeypatch):
    body = json.dumps(["x", 5, None, _relay_alert("a1")])
    run = await _run(monkeypatch, [body, '["error"]', '"error"', "[]"], source="relay")
    assert run.sent == [["a1"], OPERATIONAL, DEGRADED, DEGRADED, OPERATIONAL]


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


def _source_with_dead_second_page(second_page, monkeypatch):
    clock = {"now": time.time()}
    monkeypatch.setattr(time, "time", lambda: clock["now"])
    first_page = {}

    def get(url, **_kwargs):
        clock["now"] += POLL_SECONDS
        return _Response(second_page if "?" in url else first_page["html"])

    source = TelegramAlertSource("x", poll_seconds=0, restore_window=1200)

    async def poll(*posts):
        first_page["html"] = _page(*posts)
        return [a["id"] for a in await source.poll(MagicMock(get=get))]

    return source, poll


SECOND_PAGES = ["", (502, ""), asyncio.TimeoutError()]


@pytest.mark.parametrize("second_page", SECOND_PAGES)
async def test_dead_gap_page_delays_a_readable_alert_by_one_poll_at_most(monkeypatch, second_page):
    source, poll = _source_with_dead_second_page(second_page, monkeypatch)
    assert await poll(OLD) == []
    last_ok = source.last_ok
    assert await poll((115, _alert_text("אילת"), 0)) == []  # one retry
    assert await poll((115, _alert_text("אילת"), 0)) == ["tg-115"]
    assert source.last_ok == last_ok  # a gap is not a good read
    # The barrage goes on: no further delay, and DEGRADED after 30 s.
    for pid in (120, 125, 130):
        assert (await poll((pid, _alert_text("אילת"), 0)))[-1] == f"tg-{pid}"
    assert source.last_ok == last_ok and not source.healthy
    await poll((130, _alert_text("אילת"), 0))
    assert source.last_ok > last_ok and not source.healthy  # 126 to 129 are still unread


@pytest.mark.parametrize("second_page", SECOND_PAGES)
async def test_dead_restore_page_delays_the_restart_by_one_poll_at_most(monkeypatch, second_page):
    source, poll = _source_with_dead_second_page(second_page, monkeypatch)
    restored, new = (110, _alert_text("ניר עוז"), 60), (111, _alert_text("אילת"), 0)
    assert await poll(restored) == []
    assert await poll(restored) == ["tg-110"]
    assert not source.healthy
    assert await poll(restored, new) == ["tg-111"]  # the restored alert is not served twice
    assert source.last_error is None and not source.healthy


async def test_blank_post_after_a_dead_gap_page_hides_nothing(monkeypatch):
    """last_id is past the skipped posts by then, so an error must not lose the warning."""
    source, poll = _source_with_dead_second_page("", monkeypatch)
    await poll(OLD)
    blank = (115, "", 0)
    assert await poll(blank) == []  # one retry
    assert await poll(blank, (116, _alert_text("אילת"), 0)) == ["tg-116"]
    await poll(blank)
    assert source.last_error is None and not source.healthy


WINDOW_POLLS = main_module.INACTIVITY_TIMEOUT // POLL_SECONDS


@pytest.mark.parametrize("second_page", SECOND_PAGES)
async def test_dead_restore_page_is_degraded_for_the_restore_window(monkeypatch, second_page):
    """An alert can be on the page that was not read. New alerts still arrive and end."""
    quiet = (120, "x", 60)
    alert, clear = (121, _alert_text("אילת"), 0), (122, _clear_text("אילת"), 0)
    run = await _run(monkeypatch, [
        *[_page(quiet), second_page] * 2, _page(quiet), _page(quiet, alert),
        *[_page(quiet, alert, clear)] * (WINDOW_POLLS + 5),
    ])
    sent = [m for m in run.sent if m != "history_sync"]
    assert sent[:7] == [DEGRADED, DEGRADED, DEGRADED, ["tg-121"], DEGRADED, [], DEGRADED]
    end = sent.index(OPERATIONAL)
    # The empty list for the ended alert is not repeated, and there is no reset.
    assert set(sent[7:end - 1]) == {DEGRADED}
    assert sent[:end].count(DEGRADED) == WINDOW_POLLS + 1  # the first try, then the window
    assert sent[end - 1:end + 1] == [[], OPERATIONAL] and DEGRADED not in sent[end:]


@pytest.mark.parametrize("second_page", SECOND_PAGES)
async def test_dead_gap_page_is_degraded_for_the_restore_window(monkeypatch, second_page):
    late = _page((115, _alert_text("אילת"), 0))
    run = await _run(
        monkeypatch, [_page(OLD), *[late, second_page] * 2, *[late] * (WINDOW_POLLS + 5)]
    )
    assert run.sent[:5] == [[], OPERATIONAL, OPERATIONAL, ["tg-115"], DEGRADED]
    health = [m for m in run.sent if m in (OPERATIONAL, DEGRADED)][2:]
    assert health == [DEGRADED] * WINDOW_POLLS + [OPERATIONAL] * 6


async def test_exception_from_the_telegram_poll_sends_degraded(monkeypatch):
    real, fail = TelegramAlertSource.poll, iter([True])

    async def poll(self, session):
        if next(fail, False):
            raise RuntimeError("poll failed")
        return await real(self, session)

    monkeypatch.setattr(TelegramAlertSource, "poll", poll)
    run = await _run(monkeypatch, [_page(OLD)])
    assert run.sent == [DEGRADED, [], OPERATIONAL]


@pytest.mark.parametrize("save", ["works", "raises", "hangs"])
async def test_saving_the_posts_changes_nothing_about_alerts_or_health(monkeypatch, save):
    async def raises(*_args):
        raise ConnectionError("database down")

    async def hangs(*_args):
        await asyncio.Event().wait()

    save_posts = AsyncMock(side_effect={"works": None, "raises": raises, "hangs": hangs}[save])
    alert, late = (101, _alert_text("ניר עוז"), 0), (120, _alert_text("אילת"), 0)
    run = await _run(
        monkeypatch,
        [_page(OLD), _page(OLD, alert), "", *[_page(late), ""] * 2, _page(OLD, alert, late)],
        save_posts=save_posts,
    )
    assert run.sent == [
        [], OPERATIONAL, ["tg-101"], OPERATIONAL, OPERATIONAL, OPERATIONAL,
        ["tg-101", "tg-120"], DEGRADED, DEGRADED,
    ]
    save_posts.assert_awaited()


async def test_posts_in_hand_are_saved_when_a_second_page_is_given_up(monkeypatch):
    source, poll = _source_with_dead_second_page("", monkeypatch)
    late = (115, _alert_text("אילת"), 0)
    await poll(OLD)
    await poll(late)  # discarded, so nothing of it is saved yet
    assert sorted(source.unsaved_posts) == [100]
    await poll(late)
    assert sorted(source.unsaved_posts) == [100, 115]


async def test_replay_script_can_read_to_the_end_of_the_channel(monkeypatch):
    """There the page after the newest post is empty, which is not an error for the script."""
    path = Path(__file__).parents[1] / "scripts" / "replay_posts.py"
    spec = importlib.util.spec_from_file_location("replay_posts", path)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    posts = [(pid, _alert_text("אילת"), 500 - pid) for pid in range(100, 131)]

    class Session:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        def get(self, url, **_kwargs):
            key, _, value = url.partition("?")[2].partition("=")
            if key == "after":
                return _Response(_page(*[p for p in posts if p[0] > int(value)][:20]))
            return _Response(_page(*[p for p in posts if not key or p[0] < int(value)][-20:]))

    monkeypatch.setattr(aiohttp, "ClientSession", Session)
    now = datetime.now(timezone.utc)
    found = await script.posts_from_channel("x", now - timedelta(hours=1), now)
    assert [p[0] for p in found] == [p[0] for p in posts]


# --- One bad alert


RESTORE = _page(OLD, (101, _alert_text("ניר עוז"), 600), (102, _alert_text("זרעית"), 500))


async def test_one_bad_restored_alert_does_not_lose_the_good_one(monkeypatch):
    run = await _run(monkeypatch, [RESTORE] * 4, bad=lambda cities: "ניר עוז" in cities)
    assert run.sent == [["tg-102"]] + [DEGRADED] * 4  # no rebroadcast at each poll


GENERAL_CLEAR = "✅ עדכון (2/1/2027) 16:05\n\nהאירוע הסתיים\nטקסט"
WARNING = "מבזק (2/1/2027) 15:58\n\nאזור בדיקה\nניר עוז\n\nהתקרבו למרחב מוגן"


def _fails_once():
    first = iter([True])
    return lambda _cities: next(first, False)


@pytest.mark.parametrize("ending", ["no end", "towns", "general", "failing"])
async def test_failed_restored_alert_never_comes_back(monkeypatch, ending):
    """It can have ended meanwhile. Nothing is sent, and no empty list while it can be active."""
    if ending == "failing":
        monkeypatch.setattr(
            ingest_module, "_handle_clearance", AsyncMock(side_effect=RuntimeError("clear failed"))
        )
    text = GENERAL_CLEAR if ending == "general" else _clear_text("ניר עוז")
    posts = [OLD, (101, _alert_text("ניר עוז"), 600)]
    later = posts if ending == "no end" else [*posts, (102, text, 0)]
    for first in (posts, later):  # the all-clear comes later, or in the same batch
        run = await _run(
            monkeypatch, [_page(*first)] + [_page(*later)] * 3, bad=_fails_once()
        )
        assert run.sent == [DEGRADED] * 4
        assert not run.ws.active_events
        assert run.db.get_archived_alert_ids.await_count == 1


async def test_failed_restored_warning_does_not_open_beside_its_missile_alert(monkeypatch):
    page = _page(OLD, (101, WARNING, 700), (102, _alert_text("ניר עוז"), 600))
    run = await _run(monkeypatch, [page] * 4, bad=_fails_once())
    assert run.sent == [["tg-102"]] + [DEGRADED] * 4
    assert list(run.ws.active_events) == ["tg-102"]


async def test_failed_live_warning_does_not_stay_beside_its_missile_alert(monkeypatch):
    """The source serves live posts again for 90 s, so this one is ingested after all."""
    page = _page(OLD, (101, WARNING, 0), (102, _alert_text("ניר עוז"), 0))
    run = await _run(monkeypatch, [_page(OLD)] + [page] * 3, bad=_fails_once())
    lists = [m for m in run.sent if isinstance(m, list)]
    assert lists == [[], ["tg-102"], ["tg-102"]]


async def test_live_alert_arrives_while_a_restored_one_is_missing(monkeypatch):
    live = (102, _alert_text("זרעית"), 0)
    restored = (101, _alert_text("ניר עוז"), 600)
    run = await _run(
        monkeypatch, [_page(OLD, restored), _page(OLD, restored, live)], bad=_fails_once()
    )
    assert run.sent == [DEGRADED, ["tg-102"], DEGRADED]


async def test_ended_alert_leaves_the_dashboards_while_a_restored_one_is_missing(monkeypatch):
    """They show only the list with the live alert, so an empty list clears nothing else."""
    restored = (101, _alert_text("ניר עוז"), 600)
    live, clear = (102, _alert_text("זרעית"), 0), (103, _clear_text("זרעית"), 0)
    run = await _run(
        monkeypatch,
        [_page(OLD, restored), _page(OLD, restored, live)]
        + [_page(OLD, restored, live, clear)] * 6,
        bad=_fails_once(),
    )
    sent = [m for m in run.sent if m != "history_sync"]
    # Sent once: a dashboard that connects later can still show alerts from before the restart.
    assert sent == [DEGRADED, ["tg-102"], DEGRADED, []] + [DEGRADED] * 6


async def test_purge_runs_but_clears_no_dashboard_while_a_restored_alert_is_missing(monkeypatch):
    page = _page(
        OLD, (101, _alert_text("ניר עוז"), 600), (102, _alert_text("זרעית"), 500),
        (103, _clear_text("זרעית"), 400),
    )
    run = await _run(monkeypatch, [page] * 6, bad=lambda cities: "ניר עוז" in cities)
    assert [m for m in run.sent if m != "history_sync"] == [DEGRADED] * 6  # no [] and no reset
    run.db.save_alert.assert_awaited_once()
    assert not run.ws.active_events


async def test_missing_alert_stops_counting_when_it_is_too_old_to_be_active(monkeypatch):
    page = _page(OLD, (101, _alert_text("ניר עוז"), 1190))
    run = await _run(monkeypatch, [page] * 5, bad=lambda _cities: True)
    good = run.sent.index([])
    assert good >= 2 and run.sent == [DEGRADED] * good + [[]] + [OPERATIONAL] * (5 - good)


async def test_failed_restore_batch_releases_no_empty_list(monkeypatch):
    real, fail = ingest_module.ingest_relay_batch, iter([True])

    async def ingest(*args, **kwargs):
        if next(fail, False):
            raise RuntimeError("ingest down")
        return await real(*args, **kwargs)

    monkeypatch.setattr(main_module, "ingest_relay_batch", ingest)
    run = await _run(monkeypatch, [RESTORE] * 3)
    assert run.sent == [DEGRADED] * 3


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
    monkeypatch.setattr("src.api.mission_auth.MISSION_KEY", "operator")
    monkeypatch.setattr("src.api.ws_manager.time.time", lambda: clock["now"])
    manager = WebSocketManager(MagicMock(), engine=MagicMock(), version="1.2.3")
    async with TestClient(TestServer(manager.app)) as client:
        async def get():
            async with client.get("/") as response:
                assert response.status == 200
                return await response.json()

        body = await get()  # public: no operator key in the request
        assert set(body) == {
            "status", "version", "engine", "timestamp", "source", "last_good_fetch",
        }
        assert body["status"] == "STARTING" and body["last_good_fetch"] is None
        assert body["version"] == "1.2.3" and body["engine"] and body["timestamp"]

        manager.set_source_health(OPERATIONAL, "telegram", clock["now"])
        assert (await get())["status"] == OPERATIONAL
        manager.set_source_health(DEGRADED, "telegram", clock["now"])
        assert (await get())["status"] == DEGRADED

        manager.set_source_health(OPERATIONAL, "telegram", clock["now"])
        clock["now"] += 31  # the polling loop hangs
        assert (await get())["status"] == DEGRADED
