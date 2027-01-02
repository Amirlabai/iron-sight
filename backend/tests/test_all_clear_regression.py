"""Real all-clears of 2027-01-02: one post per region, while alerts cover several regions.

Alerts stayed on the map until the 20-minute timeout although all their towns
were cleared. After every real post, the towns on the map must be exactly the
towns with an alert that is newer than their last all-clear.
"""

import json
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.core.engine import TrackingEngine
from src.core.event_store import EventStore
from src.core.lifecycle import INACTIVITY_TIMEOUT, maintain_lifecycle
from src.core.relay_ingest import ingest_relay_batch
from src.core.threat_processor import ThreatProcessor
from src.data.data_manager import LamasDataManager
from src.services.telegram_notifier import TelegramNotifier
from src.services.telegram_source import TelegramAlertSource, parse_post
from src.utils.cluster_utils import build_merged_payloads, merge_event_group
from src.utils.config import LOCAL_DATA_FILE, TIMEZONE
from src.utils.text_utils import standardize_name

pytestmark = pytest.mark.skipif(
    not os.path.exists(LOCAL_DATA_FILE), reason="local city data not cached"
)

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "all_clear_2027_01_02_posts.json")
KAMA = "כפר כמא"


def _posts():
    with open(FIXTURE, encoding="utf-8") as f:
        return [(pid, text, datetime.fromisoformat(at)) for pid, text, at in json.load(f)]


class World:
    def __init__(self, dm, notifier=None):
        self.dm, self.notifier = dm, notifier
        self.engine = TrackingEngine(dm, db_manager=None)
        self.engine._sync_verified_history = AsyncMock()
        self.processor = ThreatProcessor(self.engine)
        self.store = EventStore()
        self.db = MagicMock(
            log_event=AsyncMock(), save_alert=AsyncMock(),
            get_consolidated_history_page=AsyncMock(return_value=([], False)),
            get_archived_alert_ids=AsyncMock(return_value=set()),
        )
        self.ws = MagicMock(broadcast=AsyncMock())

    async def lifecycle(self, now):
        await maintain_lifecycle(
            self.store, self.engine, self.db, self.ws, self.notifier, now, AsyncMock()
        )

    async def ingest(self, batch, now):
        await ingest_relay_batch(
            self.store, batch, self.dm, self.processor, self.db, self.notifier, now
        )

    async def missiles(self):
        events = await build_merged_payloads(
            self.store.active_events, self.engine, use_polygon_hulls=False
        )
        return [e for e in events if e["category"] == "missiles"]


async def _world(notifier=None):
    dm = LamasDataManager()
    await dm.load()
    return World(dm, notifier)


def _towns(events):
    return {standardize_name(c["name"]) for e in events for c in e["all_cities"]}


@pytest.mark.asyncio
async def test_map_shows_exactly_the_uncleared_towns_after_every_post():
    world = await _world()
    alerts = {}  # post id -> [posted at, towns still under alert]
    shrinks = 0
    for pid, text, at in _posts():
        now = at.timestamp()
        parsed = parse_post(pid, text, at, TIMEZONE)
        if parsed is None:
            continue
        before = {tuple(sorted(e["merged_ids"])): e for e in await world.missiles()}
        await world.lifecycle(now)
        await world.ingest([parsed], now)

        alerts = {k: v for k, v in alerts.items() if now - v[0] <= INACTIVITY_TIMEOUT}
        names = {
            standardize_name(world.dm.city_map[standardize_name(c)]["name"])
            for c in parsed.get("clearedCities") or parsed["cities"]
            if standardize_name(c) in world.dm.city_map
        }
        if parsed["kind"] == "clearance":
            for entry in alerts.values():
                entry[1] = entry[1] - names
        elif parsed["type"] == "missiles":
            alerts[pid] = [now, names]
        expected = set().union(*(v[1] for v in alerts.values())) if alerts else set()

        events = await world.missiles()
        assert _towns(events) == expected, pid
        for event in events:
            drawn = {c["name"] for cl in event["clusters"] for c in cl["cities"]}
            assert drawn == {c["name"] for c in event["all_cities"]}, (pid, event["id"])
            old = before.get(tuple(sorted(event["merged_ids"])))
            if old and len(old["all_cities"]) > len(event["all_cities"]):
                shrinks += 1
                assert [t["origin"] for t in old["trajectories"]] == [
                    t["origin"] for t in event["trajectories"]
                ], (pid, event["id"])
    assert shrinks  # the fixture really has partial all-clears

    # History keeps every town, also the cleared ones.
    await world.lifecycle(now + 2000)
    await world.lifecycle(now + 2020)
    assert len(world.store) == 0
    saved = {
        standardize_name(c["name"])
        for call in world.db.save_alert.await_args_list if call.args[0] == "missiles"
        for c in call.args[1]["all_cities"]
    }
    alerted = {
        standardize_name(world.dm.city_map[standardize_name(c)]["name"])
        for p in (parse_post(*post, TIMEZONE) for post in _posts())
        if p and p["kind"] == "alert" and p["type"] == "missiles"
        for c in p["cities"] if standardize_name(c) in world.dm.city_map
    }
    assert saved == alerted


@pytest.mark.asyncio
@pytest.mark.parametrize("cut", [0.45, 0.92])
async def test_restart_restores_the_same_map_without_notifications(cut):
    posts = _posts()
    posts = posts[: int(len(posts) * cut)]
    shift = datetime.now(timezone.utc) - posts[-1][2] - timedelta(seconds=5)
    posts = [(pid, text, at + shift) for pid, text, at in posts]

    kept = await _world()
    for pid, text, at in posts:
        parsed = parse_post(pid, text, at, TIMEZONE)
        if parsed:
            await kept.lifecycle(at.timestamp())
            await kept.ingest([parsed], at.timestamp())

    notifier = MagicMock(notify_kfar_kama_terminated=AsyncMock())
    fresh = await _world(notifier)
    src = TelegramAlertSource("x", poll_seconds=0, tz=TIMEZONE, restore_window=INACTIVITY_TIMEOUT)

    async def fetch(_session, after=None, before=None):
        return [p for p in posts if before is None or p[0] < before][-20:]

    src._fetch = fetch
    now = datetime.now(timezone.utc).timestamp()
    await fresh.ingest(await src.poll(None), now)
    await fresh.lifecycle(now)
    await kept.lifecycle(now)

    assert _towns(await kept.missiles())
    assert _towns(await fresh.missiles()) == _towns(await kept.missiles())
    notifier.notify_kfar_kama_terminated.assert_not_awaited()
    assert await src.poll(None) == []  # served once


def _alert(pid, cities, category="missiles"):
    return {"id": f"tg-{pid}", "type": category, "cities": cities, "alertDate": "2027-01-02 02:00:00"}


def _clear(pid, cities):
    return {
        "id": f"tg-{pid}", "type": "newsFlash", "cities": [],
        "instructions": "האירוע הסתיים", "clearedCities": cities,
    }


def _notifier():
    notifier = TelegramNotifier()
    notifier._enabled = True
    sent = []

    async def send(_event, *, started):
        sent.append("ACTIVE" if started else "ENDED")
        return True

    notifier._send_kfar_kama_alert = send
    return notifier, sent


@pytest.mark.asyncio
async def test_kfar_kama_one_ended_then_new_active():
    notifier, sent = _notifier()
    world = await _world(notifier)

    async def step(batch, now):
        await world.ingest(batch, now)
        await notifier.notify_events_if_kfar_kama(await world.missiles())

    await step([_alert(1, [KAMA, "כפר תבור"]), _alert(2, [KAMA])], 1000)
    assert sent == ["ACTIVE"]
    await step([_clear(3, [KAMA])], 1100)  # Kfar Tavor is still under alert
    assert sent == ["ACTIVE", "ENDED"]
    await step([_alert(4, [KAMA])], 1150)  # joins the same event
    assert sent == ["ACTIVE", "ENDED", "ACTIVE"]
    await step([_clear(5, [KAMA, "כפר תבור"])], 1200)
    assert sent == ["ACTIVE", "ENDED", "ACTIVE", "ENDED"]


@pytest.mark.asyncio
async def test_restored_kfar_kama_alert_is_silent_but_its_end_is_sent():
    notifier, sent = _notifier()
    world = await _world(notifier)
    await world.ingest([dict(_alert(1, [KAMA]), restored=True, postedAt=900.0)], 1000)
    await notifier.notify_events_if_kfar_kama(await world.missiles())
    assert sent == []
    await world.ingest([_clear(2, [KAMA])], 1100)
    assert sent == ["ENDED"]


@pytest.mark.asyncio
async def test_archived_alert_is_not_restored():
    world = await _world()
    world.db.get_archived_alert_ids.return_value = {"tg-1"}
    await world.ingest([dict(_alert(1, [KAMA]), restored=True, postedAt=900.0)], 1000)
    assert len(world.store) == 0


@pytest.mark.asyncio
async def test_infiltration_drops_marker_of_cleared_town():
    world = await _world()
    await world.ingest([_alert(1, [KAMA, "כפר תבור"], "terroristInfiltration")], 1000)
    await world.ingest([_clear(2, [KAMA])], 1100)
    view = world.store.active_events
    payload = await merge_event_group(["tg-1"], view, world.engine)
    assert [c["cities"][0]["name"] for c in payload["clusters"]] == ["כפר תבור"]
