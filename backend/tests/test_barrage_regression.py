"""Real barrage of 2027-01-02: the channel split it into many posts.

The map showed it as 9 to 10 events with Iran, Gaza and Lebanon origins, and a
"Gaza" pin in the sea near Netanya. Replays the real posts through the real
ingest, city data, processor and store.
"""

import json
import os
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.core.engine import TrackingEngine
from src.core.event_store import EventStore
from src.core.relay_ingest import ingest_relay_batch
from src.core.threat_processor import ThreatProcessor
from src.data.data_manager import LamasDataManager
from src.services.telegram_notifier import TelegramNotifier
from src.services.telegram_source import parse_post
from src.utils.cluster_utils import build_merged_payloads, group_events
from src.utils.config import LOCAL_DATA_FILE, TIMEZONE

pytestmark = pytest.mark.skipif(
    not os.path.exists(LOCAL_DATA_FILE), reason="local city data not cached"
)

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "barrage_2027_01_02_posts.json")
SCREENSHOT_POST = 36115


async def _replay(last_post=None):
    """Yield (post id, store, engine, broadcast events) after each post."""
    dm = LamasDataManager()
    await dm.load()
    engine = TrackingEngine(dm, db_manager=None)
    engine._sync_verified_history = AsyncMock()
    processor = ThreatProcessor(engine)
    store, db = EventStore(), MagicMock(log_event=AsyncMock())
    with open(FIXTURE, encoding="utf-8") as f:
        posts = json.load(f)
    for pid, text, posted in posts:
        if last_post and pid > last_post:
            return
        at = datetime.fromisoformat(posted)
        alert = parse_post(pid, text, at, TIMEZONE)
        if alert is None:
            continue
        await ingest_relay_batch(store, [alert], dm, processor, db, None, at.timestamp())
        events = await build_merged_payloads(store.active_events, engine, use_polygon_hulls=False)
        yield pid, store, engine, events


def _missiles(events):
    return [e for e in events if e["category"] == "missiles"]


@pytest.mark.asyncio
async def test_screenshot_moment_is_one_event_with_one_origin():
    async for _pid, store, _engine, events in _replay(SCREENSHOT_POST):
        pass
    assert sum(ev["category"] == "missiles" for ev in store.active_events.values()) == 19
    missiles = _missiles(events)
    assert len(missiles) == 1
    assert [t["origin"] for t in missiles[0]["trajectories"]] == ["Iran"]


@pytest.mark.asyncio
async def test_whole_barrage_pins_inside_territory_and_origin_stays_iran():
    checked = 0
    async for pid, _store, engine, events in _replay():
        for event in _missiles(events):
            for traj in event["trajectories"]:
                checked += 1
                name = engine._tactical_polygon_name(traj["origin"])
                assert engine.is_point_in_polygon(traj["marker_coords"], name, use_tactical=True), (
                    pid, event["id"], traj["origin"], traj["marker_coords"],
                )
            if len(event["all_cities"]) > 50:
                assert [t["origin"] for t in event["trajectories"]] == ["Iran"], (pid, event["id"])
    assert checked


@pytest.mark.asyncio
async def test_wave_after_a_long_pause_is_a_new_event():
    async for _pid, store, _engine, _events in _replay():
        pass
    groups = group_events(store.active_events, include_all=True)
    wave = {pid: i for i, g in enumerate(groups) for pid in g}
    assert wave["tg-36097"] == wave["tg-36115"]
    assert wave["tg-36115"] != wave["tg-36159"]  # next wave, about 8 minutes later


def _alert(lat, seen, *, origin="Iran", category="missiles", town="A", area="שרון", **extra):
    return {
        "category": category, "end_time": None, "first_seen": seen, "last_update_time": seen,
        "data": {
            "all_cities": [{"name": town, "coords": [lat, 35.0], "area": area}],
            "center": [lat, 35.0],
            "trajectories": [{"origin": origin}],
        },
        **extra,
    }


@pytest.mark.parametrize("gap_deg, pause, merged", [
    (0.044, 0, True),     # 4.9 km
    (0.046, 0, False),    # 5.1 km
    (0.01, 300, True),
    (0.01, 301, False),
])
def test_missile_merge_limits(gap_deg, pause, merged):
    events = {
        "a": _alert(32.0, 1000, origin="Iran", town="A"),
        "b": _alert(32.0 + gap_deg, 1000 + pause, origin="Gaza", town="B"),
    }
    assert (len(group_events(events)) == 1) is merged


def test_missile_does_not_merge_with_other_category():
    events = {"a": _alert(32.0, 0), "b": _alert(32.0, 0, category="newsFlash")}
    assert len(group_events(events)) == 2


@pytest.mark.asyncio
async def test_kfar_kama_announced_once_for_a_growing_event():
    notifier = TelegramNotifier()
    notifier._enabled = True
    notifier._send_kfar_kama_alert = AsyncMock(return_value=True)
    kama = [{"name": "כפר כמא"}]
    for ids in (["tg-2"], ["tg-1", "tg-2"], ["tg-2", "tg-3"]):
        await notifier.notify_events_if_kfar_kama([
            {"id": ids[0], "merged_ids": ids, "category": "missiles", "all_cities": kama}
        ])
    assert notifier._send_kfar_kama_alert.await_count == 1
