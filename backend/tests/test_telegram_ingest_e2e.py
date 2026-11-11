"""Telegram source batches through the real ingest, city data, processor and store."""

import asyncio
import os
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.core.engine import TrackingEngine
from src.core.event_store import EventStore
from src.core.relay_ingest import ingest_relay_batch
from src.core.threat_processor import ThreatProcessor
from src.data.data_manager import LamasDataManager
from src.services.telegram_source import TelegramAlertSource
from src.utils.config import LOCAL_DATA_FILE

pytestmark = pytest.mark.skipif(
    not os.path.exists(LOCAL_DATA_FILE), reason="local city data not cached"
)

NOW = datetime.now(timezone.utc)
GAZA = "🚨 ירי רקטות וטילים (11/11/2026) 16:00\n\nאזור עוטף עזה\nניר עוז, נחל עוז (15 שניות)\n\nהיכנסו למרחב המוגן"
NORTH = "✈️ חדירת כלי טיס עוין (11/11/2026) 16:01\n\nאזור קו העימות\nזרעית, שומרה\n\nהיכנסו מייד למרחב המוגן"
CLEAR_GAZA = "✅ עדכון (11/11/2026) 16:05\n\nהאירוע הסתיים\nטקסט\n\nאזור עוטף עזה\nניר עוז, נחל עוז"
CLEAR_ZARIT = "✅ עדכון (11/11/2026) 16:06\n\nהאירוע הסתיים\nטקסט\n\nאזור קו העימות\nזרעית"


def _ended(store):
    return {eid for eid, ev in store.items() if ev["end_time"] is not None}


def test_alerts_then_granular_clearances_end_exactly_the_cleared_events():
    async def run():
        dm = LamasDataManager()
        await dm.load()
        engine = TrackingEngine(dm, db_manager=None)
        engine._sync_verified_history = AsyncMock()
        engine.verified_history = []
        processor = ThreatProcessor(engine)
        store, db = EventStore(), MagicMock(log_event=AsyncMock())

        src = TelegramAlertSource("x", poll_seconds=0)
        feeds = [
            [(100, GAZA, NOW)],  # baseline
            [(101, GAZA, NOW), (102, NORTH, NOW)],
            [(103, CLEAR_GAZA, NOW)],
            [(104, CLEAR_ZARIT, NOW)],
        ]
        snapshots = []
        for feed in feeds:
            async def fetch(session, after=None, feed=feed):
                return feed
            src._fetch = fetch
            src.last_fetch = 0
            batch = await src.poll(None)
            await ingest_relay_batch(store, batch, dm, processor, db, None, 1000.0)
            snapshots.append((set(store.keys()), _ended(store)))
        return snapshots

    snaps = asyncio.run(run())
    assert snaps[1] == ({"tg-101", "tg-102"}, set())
    # Gaza all-clear ends the Gaza event (multi-word city names) and nothing else.
    assert snaps[2][1] == {"tg-101"}
    # Partial northern all-clear (Zarit only) must not end the Zarit+Shomera event.
    assert snaps[3][1] == {"tg-101"}
