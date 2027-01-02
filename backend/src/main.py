import asyncio
import aiohttp
import json
import logging
import os
import sys
import time
from datetime import datetime
from types import SimpleNamespace

from src.utils.config import (
    POLL_INTERVAL, RELAY_URL, RELAY_AUTH_KEY, TIMEZONE, VAPID_CLAIMS_EMAIL,
    LOG_LEVEL, POLL_HEARTBEAT_EVERY, WS_PORT,
    ALERT_SOURCE, TELEGRAM_ALERT_CHANNEL, TELEGRAM_POLL_SECONDS,
)
from src.db.mongo_manager import MongoManager
from src.data.data_manager import LamasDataManager
from src.core.engine import TrackingEngine
from src.core.event_store import EventStore
from src.core.threat_processor import ThreatProcessor
from src.core.lifecycle import INACTIVITY_TIMEOUT, maintain_lifecycle
from src.core.relay_ingest import ingest_relay_batch
from src.api.ws_manager import WebSocketManager
from src.services.push_manager import PushManager
from src.services.telegram_notifier import TelegramNotifier
from src.services.post_archive import PostArchive
from src.services.telegram_source import TelegramAlertSource
from src.utils.kfar_kama import collect_active_track_ids
from src.utils.cluster_utils import build_merged_payloads
from src.utils.outbound_policy import relay_upstream_label
from src.utils.observability import (
    estimate_json_bytes,
    log_broadcast,
    log_relay_poll,
    log_runtime_banner,
    rss_suffix,
)

logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s - %(name)s - %(lineno)d - %(levelname)s - %(message)s",
)
logger = logging.getLogger("IronSightTerminal")

VERSION = "0.0.0"
try:
    with open(os.path.join(os.path.dirname(__file__), "..", "..", "version.json"), "r") as f:
        vdata = json.load(f)
        VERSION = vdata.get("version", "0.0.0")
except Exception as e:
    logger.warning(f"VERSION_INIT_FAILURE: {e}")


async def main():
    logger.info(f"IRON SIGHT TACTICAL OPERATING SYSTEM (v{VERSION}) - INITIALIZING")
    if VAPID_CLAIMS_EMAIL == "mailto:ops@iron-sight.local":
        logger.warning("VAPID_CLAIMS_EMAIL is default placeholder — set a real contact in production.")

    db = MongoManager()
    await db.ensure_push_indexes()
    dm = LamasDataManager()
    engine = TrackingEngine(dm, db)
    processor = ThreatProcessor(engine)
    push_manager = PushManager(db)
    telegram_notifier = TelegramNotifier()
    ws = WebSocketManager(db, engine, VERSION, push_manager)

    await ws.start()
    await dm.load()
    log_runtime_banner(
        version=VERSION,
        relay_enabled=bool(RELAY_URL) or ALERT_SOURCE == "telegram",
        port=WS_PORT,
        python_version=sys.version.split()[0],
    )

    store = EventStore()
    poll_counter = 0
    last_good_fetch = None
    broadcast_due = False  # the alerts changed, but the dashboards do not have them yet
    alerts_shown = False  # the last alert list sent to the dashboards was not empty
    missing_until = 0  # a restored alert could not be ingested: until then it may be active

    async def broadcast_active():
        nonlocal broadcast_due, alerts_shown
        broadcast_due = True
        ws.active_events = store.active_events
        active = any(ev["end_time"] is None for ev in store.values())
        if not active and not alerts_shown and not ws.source_read:
            # Dashboards can still show alerts from before the restart, so no empty list
            # before the first OPERATIONAL; it stays due. After a list with alerts they show
            # only that list, and an alert that ended must go.
            return
        await _broadcast_multi_alert(ws, store, engine, push_manager, telegram_notifier)
        alerts_shown = active
        broadcast_due = False

    def note_missing(failed):
        """The source serves a restored alert only once, and a later try could bring back an
        alert that has ended. So say DEGRADED for as long as it can be active."""
        nonlocal missing_until
        for alert in failed:
            if alert.get("restored") and alert.get("cities") and alert.get("id") not in store:
                missing_until = max(missing_until, alert.get("postedAt", 0) + INACTIVITY_TIMEOUT)
                logger.error(f"RESTORED_ALERT_MISSING: {alert.get('id')}")

    async def ingest(alerts):
        """Ingest one upstream batch (relay or Telegram). False if an alert in it failed."""
        nonlocal broadcast_due
        now = time.time()
        failed = []
        try:
            changed = await ingest_relay_batch(
                store, alerts, dm, processor, db, telegram_notifier, now, failed=failed
            )
        except Exception:
            broadcast_due = True
            note_missing(alerts)
            raise
        note_missing(failed)
        stats = store.memory_stats()
        if changed or poll_counter % POLL_HEARTBEAT_EVERY == 0:
            log_relay_poll(
                alert_count=len(alerts),
                changed=changed,
                store_members=stats["members"],
                store_masters=stats["masters"],
                unique_cities=stats["unique_cities"],
            )
        if changed or broadcast_due:
            await broadcast_active()
        return not failed and now > missing_until

    tg_source = post_archive = None
    if ALERT_SOURCE == "telegram":
        tg_source = TelegramAlertSource(
            TELEGRAM_ALERT_CHANNEL, poll_seconds=TELEGRAM_POLL_SECONDS, tz=TIMEZONE,
            restore_window=INACTIVITY_TIMEOUT,
        )
        post_archive = PostArchive(tg_source, db)
        logger.info(f"ALERT_SOURCE: telegram channel={TELEGRAM_ALERT_CHANNEL} poll={TELEGRAM_POLL_SECONDS}s")

    source_name = "telegram" if tg_source is not None else "relay" if RELAY_URL else "none"
    upstream_label = "LIVE" if tg_source is not None else relay_upstream_label(RELAY_URL, [])

    async def broadcast_lifecycle(data):
        if data["type"] == "reset" and not ws.source_read:
            return  # clears the dashboards like an empty list: not before the first OPERATIONAL
        await ws.broadcast(data)

    lifecycle_ws = SimpleNamespace(active_events=None, broadcast=broadcast_lifecycle)

    async def run_lifecycle():
        purged = await maintain_lifecycle(
            store, engine, db, lifecycle_ws, telegram_notifier, time.time(), broadcast_active
        )
        if purged:
            stats = store.memory_stats()
            logger.info(
                f"LIFECYCLE_PURGE: active={stats['members']} "
                f"masters={stats['masters']}{rss_suffix()}"
            )

    async def poll_source(session):
        """Read the source once and ingest it. True only if all of that worked."""
        nonlocal poll_counter, last_good_fetch, upstream_label
        poll_counter += 1
        if tg_source is not None:
            alerts = await tg_source.poll(session)
            healthy, last_good_fetch = tg_source.healthy, tg_source.last_ok
            # Also when unhealthy: what it returns was really read, and some of it only once.
            try:
                return await ingest(alerts) and healthy
            finally:
                post_archive.flush()  # background task, does not wait; after the alerts

        if not RELAY_URL:
            if poll_counter % POLL_HEARTBEAT_EVERY == 0:
                stats = store.memory_stats()
                logger.info(
                    f"POLL_HEARTBEAT: relay=disabled active={stats['members']} "
                    f"ws_clients={len(ws.clients)}{rss_suffix()}"
                )
            return False

        upstream_label = relay_upstream_label(RELAY_URL, [])
        alerts = await _fetch_relay(session)
        if alerts is None:
            return False
        last_good_fetch = time.time()
        upstream_label = relay_upstream_label(RELAY_URL, alerts)
        return await ingest(alerts)

    async def report_health(ok):
        status = "OPERATIONAL" if ok else "DEGRADED"
        ws.set_source_health(status, source_name, last_good_fetch)
        await ws.broadcast({
            "type": "health_status",
            "status": status,
            "upstream_source": upstream_label,
            "timestamp": datetime.now(TIMEZONE).isoformat(),
            "version": VERSION,
        })

    try:
        async with aiohttp.ClientSession(headers={"User-Agent": "IronSight/0.0.0"}) as session:
            while True:
                try:
                    await run_lifecycle()
                except Exception as e:  # must not stop the reading of new alerts
                    logger.error(f"LIFECYCLE_ERROR: {e}{rss_suffix()}", exc_info=True)

                ok = False
                try:
                    ok = await poll_source(session)
                except Exception as e:
                    logger.error(f"RUNTIME_ERROR: {e}{rss_suffix()}", exc_info=True)

                # Once per poll, whatever happened, and only after ingest and broadcast.
                try:
                    await report_health(ok)
                except Exception as e:
                    logger.error(f"HEALTH_BROADCAST_ERROR: {e}{rss_suffix()}", exc_info=True)

                await asyncio.sleep(POLL_INTERVAL)
    finally:
        await _drain_push_tasks(push_manager)
        await telegram_notifier.close()
        await ws.stop()


async def _fetch_relay(session):
    """The relay's current alerts, or None if they could not be read."""
    try:
        async with session.get(
            RELAY_URL,
            headers={"x-relay-auth": RELAY_AUTH_KEY},
            timeout=aiohttp.ClientTimeout(total=5),
        ) as resp:
            if resp.status != 200:
                logger.warning(f"RELAY_DEGRADED: status={resp.status}{rss_suffix()}")
                return None
            data = json.loads(await resp.text())
            entries = data if isinstance(data, list) else [data] if data else []
            alerts = [a for a in entries if isinstance(a, dict)]
            if len(alerts) < len(entries):
                logger.warning(f"RELAY_BAD_ENTRIES: {len(entries) - len(alerts)} are not objects")
            # Nothing usable in a reply that is not empty: not the same as "no alerts".
            return alerts if alerts or not entries else None
    except asyncio.TimeoutError:
        logger.warning(f"RELAY_TIMEOUT: upstream did not respond within 5s{rss_suffix()}")
    except aiohttp.ClientError as net_err:
        logger.error(f"RELAY_CONNECTION_FAILURE: {net_err}{rss_suffix()}")
    return None


_push_tasks = set()  # running push fan-outs; asyncio itself keeps only a weak reference
PUSH_DRAIN_SECONDS = 12  # as long as one push send may take


async def _push_fanout(push_manager, events, active_events):
    try:
        await push_manager.notify_matching_subscriptions(events, active_events)
    except Exception as e:
        logger.error(f"PUSH_FANOUT_FAIL: {e}", exc_info=True)


async def _drain_push_tasks(push_manager, timeout=PUSH_DRAIN_SECONDS):
    """Shutdown: let running sends finish, cancel what is left, then close push."""
    if _push_tasks:
        _, pending = await asyncio.wait(set(_push_tasks), timeout=timeout)
        if pending:
            logger.warning("PUSH_DRAIN_TIMEOUT: cancelling the remaining pushes")
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        _push_tasks.difference_update({t for t in _push_tasks if t.done()})
    push_manager.close()


async def _broadcast_multi_alert(ws, store, engine, push_manager=None, telegram_notifier=None):
    """Push the full active events array to all connected clients."""
    state_hash = store.compute_broadcast_hash()
    cache_hit = store.merge_cache_valid(state_hash)
    if cache_hit:
        events_list = store.get_cached_merge_payloads()
    else:
        events_list = await build_merged_payloads(
            store.active_events, engine, threshold_km=15, use_polygon_hulls=True
        )
        store.set_merge_cache(state_hash, events_list)

    payload = {"type": "multi_alert", "events": events_list}
    log_broadcast(
        event_count=len(events_list),
        cache_hit=cache_hit,
        payload_bytes=estimate_json_bytes(payload),
    )

    await ws.broadcast(payload)

    push_events = [e for e in events_list if not e.get("is_simulation")]
    if push_manager:
        # In the background: polling for new alerts must not wait for the phones.
        # Also with no events left, so that a waiting push for an ended event is dropped.
        task = asyncio.create_task(_push_fanout(push_manager, push_events, store.active_events))
        _push_tasks.add(task)
        task.add_done_callback(_push_tasks.discard)

    if telegram_notifier and events_list:
        active_ids = collect_active_track_ids(events_list, store.active_events)
        telegram_notifier.clear_stale_keys(active_ids)
        telegram_notifier.schedule_notify_events_if_kfar_kama(events_list)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("SYSTEM_SHUTDOWN")
