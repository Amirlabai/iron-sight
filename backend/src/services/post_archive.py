"""Saves the original channel posts in the background, so alerts never wait for the database."""

import asyncio
import logging
import time

logger = logging.getLogger("IronSightTerminal")

SAVE_TIMEOUT_S = 20
RETRY_AFTER_S = 30


class PostArchive:
    def __init__(self, source, db):
        self.source = source
        self.db = db
        self.retry_at = 0.0
        self._task = None

    def flush(self):
        """Start one save if posts are waiting. Returns immediately."""
        busy = self._task is not None and not self._task.done()
        if busy or not self.source.unsaved_posts or time.time() < self.retry_at:
            return
        self._task = asyncio.create_task(self._save(dict(self.source.unsaved_posts)))

    async def _save(self, posts):
        try:
            await asyncio.wait_for(
                self.db.save_posts(self.source.channel, list(posts.values())), SAVE_TIMEOUT_S
            )
        except Exception as e:
            self.retry_at = time.time() + RETRY_AFTER_S
            logger.warning(f"POST_ARCHIVE_FAILED: {len(posts)} posts kept for retry: {type(e).__name__}: {e}")
            return
        for pid in posts:
            self.source.unsaved_posts.pop(pid, None)
        logger.info(f"POST_ARCHIVE: {len(posts)} posts saved")
