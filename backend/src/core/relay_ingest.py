"""Relay batch ingest: clearance signals and threat detections."""

import logging
from datetime import datetime

from src.core.lifecycle import end_event, notify_ended
from src.utils.config import TIMEZONE
from src.utils.kfar_kama import is_kfar_kama_city
from src.utils.text_utils import standardize_name

logger = logging.getLogger("IronSightTerminal")

# Pikud HaOref may emit a newsFlash clearance without alert_id; end all live events.
CLEARANCE_BROADCAST_ALL_WHEN_UNKNOWN_ID = True


async def ingest_relay_batch(store, alerts, dm, processor, db, telegram_notifier, now, failed=None):
    """
    Process one relay poll batch.
    Returns True if client-visible state changed.
    Alerts that raised are added to the list `failed`.
    """
    has_newsflash_in_batch = any(
        a.get("type") == "newsFlash" and (a.get("data") or a.get("cities"))
        for a in alerts
    )
    changed = False
    failed = [] if failed is None else failed
    state_before = store.compute_broadcast_hash()

    # Reloaded posts after a start: rebuild the state, but send no notifications.
    restoring = any(a.get("restored") for a in alerts)
    live_notifier = telegram_notifier
    archived = set()
    if restoring:
        telegram_notifier = None
        archived = await db.get_archived_alert_ids([a["id"] for a in alerts if a.get("restored")])

    for alert_payload in alerts:
        try:
            a_type = str(alert_payload.get("type", ""))
            instructions = str(alert_payload.get("instructions", ""))
            alert_id = alert_payload.get("id")

            is_warning = a_type == "newsFlash" and (alert_payload.get("data") or alert_payload.get("cities"))
            is_clearance = "האירוע הסתיים" in instructions or (a_type == "newsFlash" and not is_warning)

            if is_clearance:
                if await _handle_clearance(
                    store, dm, db, telegram_notifier, now, alert_id, instructions, store.active_events,
                    cleared_cities=alert_payload.get("clearedCities"),
                ):
                    changed = True
                continue

            if a_type not in ("missiles", "hostileAircraftIntrusion", "terroristInfiltration", "earthQuake", "newsFlash"):
                continue
            if not alert_id:
                continue
            restored = bool(alert_payload.get("restored"))
            posted_at = alert_payload.get("postedAt", now)
            seen_at = posted_at if restored else now

            cities_raw = alert_payload.get("data") or alert_payload.get("cities", [])
            if isinstance(cities_raw, str):
                cities_raw = [cities_raw]
            if is_warning:
                # Before the archive check: a warning that the first wave ended is
                # in history, but after a restart the next wave still needs it.
                store.remember_warning(alert_id, cities_raw, posted_at)
            if alert_id in archived:
                continue
            if not cities_raw:
                logger.warning(f"EMPTY_PAYLOAD: {alert_id} ({a_type}) - No city data in payload.")
                continue

            is_simulation = alert_payload.get("is_simulation", False)
            allow_strategic = (
                has_newsflash_in_batch
                or store.has_active_newsflash()
                or (a_type == "missiles" and store.was_warned(cities_raw, posted_at))
            )
            analysis = await processor.process(
                a_type,
                cities_raw,
                active_events=None,
                has_newsflash_in_batch=allow_strategic,
                use_polygon_hulls=False,
            )
            if not analysis:
                continue

            if a_type == "missiles":
                if await _supersede_newsflash(store, analysis, alert_id, is_simulation, db, telegram_notifier, now):
                    changed = True

            event_time = (
                alert_payload.get("alertDate", "").replace(" ", "T")
                or datetime.now(TIMEZONE).isoformat()
            )

            if alert_id in store:
                upd_changed, new_count, total_cities = await store.apply_rolling_update(
                    alert_id,
                    analysis,
                    a_type,
                    is_simulation,
                    event_time,
                    now,
                    processor,
                    allow_strategic,
                )
                if upd_changed:
                    master_id = store.get(alert_id, {}).get("master_id", alert_id)
                    full_analysis = store.master_data_for_persist(master_id)
                    logger.info(
                        f"ROLLING_UPDATE: {alert_id} ({a_type}) - +{new_count} new cities. Total: {total_cities}"
                    )
                    if not is_simulation and full_analysis:
                        await db.log_event(alert_id, a_type, "UPDATED", full_analysis)
                    changed = True
            else:
                analysis["id"] = alert_id
                city_count = await store.register_detection(
                    alert_id,
                    analysis,
                    a_type,
                    is_simulation,
                    event_time,
                    seen_at,
                    processor=processor,
                    has_newsflash_in_batch=allow_strategic,
                    restored=restored,
                )
                logger.info(
                    f"DETECTION_SIGNAL: {alert_id} ({a_type}) - "
                    f"{city_count} cities detected. Active events: {len(store)}"
                )
                if not is_simulation and not restored:
                    master_id = store.get(alert_id, {}).get("master_id", alert_id)
                    persist_data = store.master_data_for_persist(master_id) or analysis
                    await db.log_event(alert_id, a_type, "DETECTED", persist_data)
                changed = True
        except Exception:  # one bad alert must not lose the others
            logger.exception("ALERT_INGEST_FAILURE: %.300s", alert_payload)
            failed.append(alert_payload)

    # A failed alert can be half registered. Only then broadcast it: the source can serve a
    # bad alert again at every poll.
    if failed and store.compute_broadcast_hash() != state_before:
        changed = True

    if restoring:
        logger.info(f"ALERTS_RESTORED: {len(store)} alerts reloaded from recent posts")
        if live_notifier:
            live_notifier.mark_announced({
                eid for eid, ev in store.items()
                if ev["end_time"] is None
                and ev["category"] != "newsFlash"
                and any(is_kfar_kama_city(c) for c in ev["data"].get("all_cities", []))
            })
    return changed


async def _handle_clearance(
    store, dm, db, telegram_notifier, now, alert_id, instructions, active_events, cleared_cities=None
):
    if cleared_cities:
        # Explicit city list (Telegram source): exact, no area-wide widening.
        return await _clear_towns(store, db, telegram_notifier, now, cleared_cities)

    target_ended_cities = []
    for area, cities_dict in dm.areas.items():
        if area in instructions:
            target_ended_cities.extend(cities_dict.keys())
    for city in dm.city_map.keys():
        if city in instructions:
            target_ended_cities.append(city)

    ended_ids = []
    if target_ended_cities:
        # Compare standardized names on both sides: city_map keys are
        # standardized, all_cities names are display names with spaces.
        target_set = {standardize_name(c) for c in target_ended_cities}
        store.forget_warnings(target_set)
        for eid, ev in active_events.items():
            if ev["end_time"] is None:
                ev_cities = {standardize_name(c["name"]) for c in ev["data"].get("all_cities", [])}
                if ev_cities and ev_cities.issubset(target_set):
                    ended_ids.append(eid)

        for eid in ended_ids:
            await end_event(
                store, eid, now, db, telegram_notifier,
                lifecycle_status="cleared",
                log_message=f"GRANULAR_END_SIGNAL: {eid} terminated based on region match in newsFlash.",
            )
        return bool(ended_ids)

    if alert_id and alert_id in store:
        store.forget_warnings({
            standardize_name(c["name"]) for c in store[alert_id]["full_cities"] if c.get("name")
        })
        await end_event(
            store, alert_id, now, db, telegram_notifier,
            lifecycle_status="cleared",
            log_message=f"END_SIGNAL_RECEIVED: {alert_id}",
        )
        return True

    if (alert_id is None or alert_id not in store) and CLEARANCE_BROADCAST_ALL_WHEN_UNKNOWN_ID:
        store.forget_warnings()
        for eid, ev in list(store.items()):
            if ev["end_time"] is None:
                await end_event(store, eid, now, db, telegram_notifier, lifecycle_status="cleared")
        if store:
            logger.info(f"END_SIGNAL_BROADCAST: All {len(store)} active events marked for termination.")
        return True

    return False


async def _clear_towns(store, db, telegram_notifier, now, cleared_cities):
    """
    One all-clear is split into several posts by region, and one alert can cover
    several regions. Each post removes its towns; an alert ends with its last town.
    """
    cleared = {standardize_name(c) for c in cleared_cities}
    store.forget_warnings(cleared)
    newly = store.clear_towns(cleared)
    for eid, towns in newly.items():
        ev = store[eid]
        if not ev["data"]["all_cities"]:
            await end_event(
                store, eid, now, db, telegram_notifier,
                lifecycle_status="cleared",
                log_message=f"GRANULAR_END_SIGNAL: {eid} ended, all towns cleared.",
            )
            continue
        logger.info(
            f"PARTIAL_CLEAR: {eid} - {len(towns)} towns cleared, "
            f"{len(ev['data']['all_cities'])} still active"
        )
        if not ev["data"].get("is_simulation"):
            await db.log_event(eid, ev["category"], "PARTIAL_CLEAR", ev["data"])
        if any(is_kfar_kama_city(c) for c in towns):
            await notify_ended(
                store, eid, dict(ev["data"], all_cities=ev["full_cities"]),
                ev["category"], telegram_notifier,
            )
    return bool(newly)


async def _supersede_newsflash(store, analysis, alert_id, is_simulation, db, telegram_notifier, now):
    incoming_cities = {c["name"] for c in analysis.get("all_cities", [])}
    changed = False
    for gid, gv in list(store.items()):
        if gv["category"] == "newsFlash" and gv["end_time"] is None:
            gv_cities = {c["name"] for c in gv["data"].get("all_cities", [])}
            if gv_cities.intersection(incoming_cities):
                skip_db_log = gv["data"].get("is_simulation") or is_simulation
                await end_event(
                    store, gid, now, db, telegram_notifier,
                    lifecycle_status="superseded",
                    log_status="SUPERSEDED",
                    skip_db_log=skip_db_log,
                    log_message=f"NEWSFLASH_SUPERSEDED: {gid} terminated by incoming missile alert {alert_id}",
                )
                changed = True
    return changed
