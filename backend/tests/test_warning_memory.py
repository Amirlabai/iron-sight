"""Real posts of 2027-01-02, 15:32 to 15:45: the second wave came after the first
wave had ended the early warning, so the map showed 276 towns as a Gaza salvo.
"""

import json
import os
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.core import event_store
from src.core.engine import TrackingEngine
from src.core.event_store import EventStore
from src.core.relay_ingest import ingest_relay_batch
from src.core.threat_processor import ThreatProcessor
from src.data.data_manager import LamasDataManager
from src.services.telegram_source import parse_post
from src.utils.cluster_utils import build_merged_payloads
from src.utils.config import LOCAL_DATA_FILE, TIMEZONE, WARNING_MEMORY_S

needs_city_data = pytest.mark.skipif(
    not os.path.exists(LOCAL_DATA_FILE), reason="local city data not cached"
)
FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "second_wave_2027_01_02_posts.json")
FIRST_WAVE = 36552


def _alerts():
    with open(FIXTURE, encoding="utf-8") as f:
        for pid, text, at in json.load(f):
            at = datetime.fromisoformat(at)
            yield pid, dict(parse_post(pid, text, at, TIMEZONE), postedAt=at.timestamp())


async def _world():
    dm = LamasDataManager()
    await dm.load()
    engine = TrackingEngine(dm, db_manager=None)
    engine._sync_verified_history = AsyncMock()
    db = MagicMock(log_event=AsyncMock(), get_archived_alert_ids=AsyncMock(return_value=set()))
    return dm, engine, ThreatProcessor(engine), EventStore(), db


async def _events(store, engine):
    events = await build_merged_payloads(store.active_events, engine, use_polygon_hulls=False)
    return {
        e["id"]: (len(e["all_cities"]), [t["origin"] for t in e["trajectories"]])
        for e in events if e["category"] == "missiles"
    }


@needs_city_data
@pytest.mark.asyncio
@pytest.mark.parametrize("memory_s, origin", [(WARNING_MEMORY_S, "Iran"), (0, "Gaza")])
async def test_second_wave_keeps_the_origin_of_the_warning(monkeypatch, memory_s, origin):
    monkeypatch.setattr(event_store, "WARNING_MEMORY_S", memory_s)  # 0: the old behavior
    dm, engine, processor, store, db = await _world()
    for _pid, alert in _alerts():
        await ingest_relay_batch(store, [alert], dm, processor, db, None, alert["postedAt"])
    events = await _events(store, engine)
    assert events["tg-36552"] == (108, ["Iran"])
    assert events["tg-36553"] == (276, [origin])
    assert set(events) == {"tg-36552", "tg-36553", "tg-36559"}


@needs_city_data
@pytest.mark.asyncio
async def test_memory_survives_a_restart_between_the_waves():
    dm, engine, processor, store, db = await _world()
    alerts = list(_alerts())
    before = [dict(a, restored=True) for pid, a in alerts if pid <= FIRST_WAVE]
    db.get_archived_alert_ids.return_value = {a["id"] for a in before}  # all are in history
    await ingest_relay_batch(store, before, dm, processor, db, None, alerts[5][1]["postedAt"])
    assert not store
    for pid, alert in alerts:
        if pid > FIRST_WAVE:
            await ingest_relay_batch(store, [alert], dm, processor, db, None, alert["postedAt"])
    assert (await _events(store, engine))["tg-36553"] == (276, ["Iran"])


@needs_city_data
@pytest.mark.asyncio
@pytest.mark.parametrize("clearance", [
    {"instructions": "האירוע הסתיים", "clearedCities": None},  # all towns of the second wave
    {"instructions": "האירוע הסתיים"},  # relay all-clear without towns
])
async def test_all_clear_ends_the_memory_without_an_active_alert(clearance):
    dm, engine, processor, store, db = await _world()
    alerts = dict(_alerts())
    for pid in range(36548, FIRST_WAVE):
        await ingest_relay_batch(store, [alerts[pid]], dm, processor, db, None, alerts[pid]["postedAt"])
    for eid in list(store.keys()):
        store.pop(eid)
    if "clearedCities" in clearance:
        clearance = dict(clearance, clearedCities=alerts[36553]["cities"])
    now = alerts[36553]["postedAt"]
    await ingest_relay_batch(
        store, [{"id": "c", "type": "newsFlash", "cities": [], **clearance}], dm, processor, db, None, now
    )
    await ingest_relay_batch(store, [alerts[36553]], dm, processor, db, None, now)
    assert not store["tg-36553"]["allow_strategic"]


def test_memory_limit_town_and_repeated_polls():
    store = EventStore()
    store.remember_warning("w", ["תל אביב - מזרח"], 1000)
    store.remember_warning("w", ["תל אביב - מזרח"], 1090)  # same warning, next poll
    assert store.was_warned(["תל אביב - מזרח"], 1000 + WARNING_MEMORY_S)
    assert not store.was_warned(["תל אביב - מזרח"], 1001 + WARNING_MEMORY_S)
    assert not store.was_warned(["חיפה - מערב"], 1000)
    store.forget_warnings(store._warnings["w"]["towns"])
    store.remember_warning("w", ["תל אביב - מזרח"], 1100)  # old post after the all-clear
    assert not store.was_warned(["תל אביב - מזרח"], 1100)
    store.remember_warning("w2", ["תל אביב - מזרח"], 1100)
    assert store.was_warned(["תל אביב - מזרח"], 1100)
