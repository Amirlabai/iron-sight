"""Original posts are saved in the background and never hold up alerts."""

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.db.mongo_manager import MongoManager
from src.services import post_archive
from src.services.post_archive import PostArchive
from src.services.telegram_source import TelegramAlertSource

NOW = datetime.now(timezone.utc)
ALERT = "🚨 ירי רקטות וטילים (11/11/2026) 16:00\n\nאזור עוטף עזה\nניר עוז (15 שניות)\n\nהיכנסו למרחב המוגן"
POSTS = [(1, ALERT, NOW), (2, ALERT, NOW), (3, "הודעה כללית", NOW), (4, ALERT, NOW - timedelta(hours=1))]


async def _source():
    source = TelegramAlertSource("chan", poll_seconds=0)
    for feed in (POSTS[:1], POSTS):
        source._fetch = AsyncMock(return_value=feed)
        source.last_fetch = 0
        batch = await source.poll(None)
    assert [a["id"] for a in batch] == ["tg-2"]
    return source


@pytest.mark.asyncio
async def test_every_post_is_saved_once_also_unrecognised_and_old_posts():
    source, db = await _source(), MagicMock(save_posts=AsyncMock())
    archive = PostArchive(source, db)
    archive.flush()
    await archive._task
    db.save_posts.assert_awaited_once_with("chan", POSTS)
    source.last_fetch = 0
    await source.poll(None)
    archive.flush()
    assert db.save_posts.await_count == 1


@pytest.mark.asyncio
async def test_hanging_save_does_not_block_and_is_kept_for_retry(monkeypatch):
    monkeypatch.setattr(post_archive, "SAVE_TIMEOUT_S", 0.05)
    started = []

    async def hang(*_args):
        started.append(1)
        await asyncio.sleep(60)

    source = await _source()
    archive = PostArchive(source, MagicMock(save_posts=hang))
    archive.flush()
    archive.flush()  # one save at a time
    source.last_fetch = 0
    assert [a["id"] for a in await source.poll(None)] == ["tg-2"]
    await archive._task
    assert started == [1]
    assert sorted(source.unsaved_posts) == [1, 2, 3, 4]
    archive.flush()  # waits for RETRY_AFTER_S
    assert started == [1]


@pytest.mark.asyncio
async def test_saved_document_keeps_text_and_expires_by_real_date():
    db = MongoManager.__new__(MongoManager)
    db.telegram_posts = MagicMock(bulk_write=AsyncMock(), create_index=AsyncMock())
    db._post_index_ensured = False
    await db.save_posts("chan", POSTS[:1])
    await db.save_posts("chan", POSTS[1:2])
    op = db.telegram_posts.bulk_write.await_args_list[0].args[0][0]
    assert op._filter == {"_id": "chan/1"}
    doc = op._doc["$setOnInsert"]
    assert doc["text"] == ALERT and doc["posted_at"] is NOW
    db.telegram_posts.create_index.assert_awaited_once_with("posted_at", expireAfterSeconds=365 * 86400)
