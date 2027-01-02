"""Replay original Pikud HaOref posts of a time range through the clustering code.

Read-only: posts come from MongoDB, the public channel or a saved file, and the
replay uses a stand-in database. Times are Israel time. Run from backend/:

  .venv/Scripts/python.exe scripts/replay_posts.py --from "2027-01-02 15:30" --to "2027-01-02 15:50"
  ... --source channel            read t.me instead of MongoDB
  ... --file replays/posts.json   replay a saved file again

The list has every event seen at any step. An alert that joined another event some
seconds later also has its own line, with a short time on the map.

Verified history is not loaded, so an origin that production chose with the
verified-history matcher can differ.
"""

import argparse
import asyncio
import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BACKEND)

from src.core.engine import TrackingEngine  # noqa: E402
from src.core.event_store import EventStore  # noqa: E402
from src.core.lifecycle import maintain_lifecycle  # noqa: E402
from src.core.relay_ingest import ingest_relay_batch  # noqa: E402
from src.core.threat_processor import ThreatProcessor  # noqa: E402
from src.data.data_manager import LamasDataManager  # noqa: E402
from src.services.telegram_source import EmptyPage, TelegramAlertSource, parse_post  # noqa: E402
from src.utils.cluster_utils import build_merged_payloads  # noqa: E402
from src.utils.config import (  # noqa: E402
    COLLECTION_POSTS, DB_NAME, MONGO_URI, TELEGRAM_ALERT_CHANNEL, TIMEZONE,
)

# Warnings and alerts from before the range still affect its first events.
WARM_UP = timedelta(minutes=40)


def israel_time(text):
    return datetime.fromisoformat(text).replace(tzinfo=TIMEZONE)


async def posts_from_mongo(channel, start, end):
    from motor.motor_asyncio import AsyncIOMotorClient
    if not MONGO_URI:
        raise SystemExit("MONGO_URI is not set in backend/.env. Use --source channel.")
    client = AsyncIOMotorClient(MONGO_URI, tz_aware=True, serverSelectionTimeoutMS=10000)
    try:
        query = {"channel": channel, "posted_at": {"$gte": start, "$lte": end}}
        return [
            (d["post_id"], d["text"], d["posted_at"])
            async for d in client[DB_NAME][COLLECTION_POSTS].find(query).sort("post_id", 1)
        ]
    finally:
        client.close()


async def posts_from_channel(channel, start, end):
    import aiohttp
    source = TelegramAlertSource(channel)

    async with aiohttp.ClientSession(headers={"User-Agent": "Mozilla/5.0"}) as session:
        async def fetch(**where):
            for attempt in range(4):
                try:
                    return await source._fetch(session, **where)
                except EmptyPage:
                    return []  # the end of the channel
                except (aiohttp.ClientError, asyncio.TimeoutError):
                    if attempt == 3:
                        raise
                    await asyncio.sleep(1 + attempt)

        newest = await fetch()
        if not newest:
            raise SystemExit("The channel page has no posts.")
        low, high = 1, newest[-1][0] + 1  # the first post at or after start is in [low, high]
        while high - low > 20:
            middle = (low + high) // 2
            page = await fetch(before=middle)
            if page and page[-1][2] >= start:
                high = page[-1][0]
            else:
                low = middle
        found, last = {}, max(low - 21, 1)
        while True:
            page = [p for p in await fetch(after=last) if p[0] > last]
            found.update({p[0]: p for p in page if start <= p[2] <= end})
            if not page or page[-1][2] > end:
                return [found[pid] for pid in sorted(found)]
            last = page[-1][0]


async def replay(posts, on_step=None):
    """Replay posts in order. Returns {event id: summary} for everything shown on the map."""
    dm = LamasDataManager()
    await dm.load()
    engine = TrackingEngine(dm, db_manager=None)
    engine._sync_verified_history = AsyncMock()
    processor, store = ThreatProcessor(engine), EventStore()
    db = MagicMock(
        log_event=AsyncMock(), save_alert=AsyncMock(),
        get_consolidated_history_page=AsyncMock(return_value=([], False)),
        get_archived_alert_ids=AsyncMock(return_value=set()),
    )
    ws = MagicMock(broadcast=AsyncMock())
    seen = {}
    for pid, text, posted_at in posts:
        now = posted_at.timestamp()
        await maintain_lifecycle(store, engine, db, ws, None, now, AsyncMock())
        alert = parse_post(pid, text, posted_at, TIMEZONE)
        if alert is None:
            continue
        await ingest_relay_batch(
            store, [dict(alert, postedAt=now)], dm, processor, db, None, now
        )
        events = await build_merged_payloads(store.active_events, engine, use_polygon_hulls=False)
        for event in events:
            origins = ", ".join(t["origin"] for t in event.get("trajectories") or []) or "-"
            row = seen.setdefault(event["id"], {
                "category": event["category"], "first": posted_at, "last": posted_at,
                "towns": 0, "posts": 0, "origins": [],
            })
            row["last"] = posted_at
            row["towns"] = max(row["towns"], len(event["all_cities"]))
            row["posts"] = max(row["posts"], len(event.get("merged_ids") or [1]))
            if not row["origins"] or row["origins"][-1] != origins:
                row["origins"].append(origins)
        if on_step:
            on_step(pid, posted_at, alert, store, events)
    return seen


def print_events(seen, start, end):
    print(f"{'Event':<10} {'First post':<20} {'Last seen':<9} {'Posts':>5} {'Towns':>5}  Type / origin")
    for eid, row in seen.items():
        if (start and row["last"] < start) or (end and row["first"] > end):
            continue
        first, last = (row[k].astimezone(TIMEZONE) for k in ("first", "last"))
        print(
            f"{eid:<10} {first:%Y-%m-%d %H:%M:%S}  {last:%H:%M:%S}  {row['posts']:>5} "
            f"{row['towns']:>5}  {row['category']} / {' -> '.join(row['origins'])}"
        )


async def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--from", dest="start", type=israel_time, help="Israel time, 2027-01-02 15:30")
    parser.add_argument("--to", dest="end", type=israel_time)
    parser.add_argument("--source", choices=("mongo", "channel"), default="mongo")
    parser.add_argument("--channel", default=TELEGRAM_ALERT_CHANNEL)
    parser.add_argument("--file", help="replay this saved file; no download")
    parser.add_argument("--out", help="output file (default: backend/replays/...)")
    args = parser.parse_args()

    if args.file:
        with open(args.file, encoding="utf-8") as f:
            posts = [(pid, text, datetime.fromisoformat(at)) for pid, text, at in json.load(f)]
    else:
        if not args.start or not args.end or args.end <= args.start:
            parser.error("give --from and a later --to, or --file")
        load = posts_from_mongo if args.source == "mongo" else posts_from_channel
        posts = await load(
            args.channel,
            (args.start - WARM_UP).astimezone(timezone.utc),
            args.end.astimezone(timezone.utc),
        )
        if not posts:
            raise SystemExit(f"No posts in this range ({args.source}).")
        out = args.out or os.path.join(
            BACKEND, "replays", f"posts_{args.start:%Y%m%d_%H%M}_{args.end:%Y%m%d_%H%M}.json"
        )
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        with open(out, "w", encoding="utf-8") as f:
            json.dump([(p, t, at.isoformat()) for p, t, at in posts], f, ensure_ascii=False, indent=1)
        print(f"{len(posts)} posts saved (with {WARM_UP.seconds // 60} minutes before the range): {out}")
    print_events(await replay(posts), args.start, args.end)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    logging.disable(logging.WARNING)
    asyncio.run(main())
