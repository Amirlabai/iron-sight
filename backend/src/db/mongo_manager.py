import logging
from datetime import date, datetime, timedelta, timezone
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo import UpdateOne
from src.utils.config import (
    MONGO_URI, DB_NAME, COLLECTION_SALVO, COLLECTION_DRONE,
    COLLECTION_INFILTRATION, COLLECTION_SEISMIC, COLLECTION_NEWSFLASH,
    COLLECTION_LOGS, COLLECTION_POSTS, COLLECTION_PUSH, POST_RETENTION_DAYS, TIMEZONE,
)

logger = logging.getLogger("IronSightBackend")

# Event `time` is stored as text: Jerusalem local time without an offset, or ISO
# text with an offset. Text order is time order only between values of one shape,
# so the history filter compares each shape with the limits written in that shape.
_TIME_TEXT = r"\d{4}-\d\d-\d\d%s\d\d:\d\d(:\d\d(\.\d+)?)?"
_KNOWN_OFFSETS = {
    r"\+02(:?00)?": timedelta(hours=2),
    r"\+03(:?00)?": timedelta(hours=3),
    r"(Z|[+-]00(:?00)?)": timedelta(0),
}
_HOUR = timedelta(hours=1)


def _clock_change(after, until):
    """First instant in (after, until] with a new Jerusalem offset, or None."""
    offset = after.astimezone(TIMEZONE).utcoffset()
    if until.astimezone(TIMEZONE).utcoffset() == offset:
        return None
    instant = after.replace(second=0, microsecond=0)
    while instant.astimezone(TIMEZONE).utcoffset() == offset:
        instant += timedelta(minutes=1)
    return instant


def _local_ranges(start, end):
    """
    Jerusalem clock ranges [low, high) that can hold an event in [start, end).
    Around a clock change a value without an offset can have two readings: it is
    kept when either one is inside. `end` is a midnight, never near a change.
    """
    def wall(instant):
        return instant.astimezone(TIMEZONE).replace(tzinfo=None)

    high = wall(end) if end else None
    if start is None:
        return [(None, high)]
    low = wall(start)
    # Autumn: the clock is about to go back, so later events can show an earlier hour.
    change = _clock_change(start, start + _HOUR)
    if change:
        low = min(low, wall(change))
    ranges = [(low, high)]
    # Spring: the clock just skipped an hour. A value inside the gap, read with the
    # old offset, can still be after `start`.
    change = _clock_change(start - _HOUR, start)
    if change:
        old_low = wall(start - _HOUR) + _HOUR
        if old_low < wall(change):
            ranges.append((old_low, wall(change)))
    return ranges


def _limit_text(wall, separator):
    # "HH:MM" sorts at or before every spelling of that minute, also one without seconds.
    return wall.isoformat(separator, timespec="seconds" if wall.second else "minutes")


def _text_range(low, high, separator):
    limits = {}
    if low is not None:
        limits["$gte"] = _limit_text(low, separator)
    if high is not None:
        limits["$lt"] = _limit_text(high, separator)
    return limits


def _time_window_query(start, end):
    """
    MongoDB filter for events with start <= time < end (UTC datetimes or None).
    The top-level `time` range is wide enough for every offset and lets an index on
    `time` narrow the search; the `$or` then decides exactly, per stored shape.
    """
    if start is None and end is None:
        return {}
    if start is not None:
        # Stored times have whole seconds: an event in the starting second counts.
        start = start.replace(microsecond=0)

    def shifted(instant, offset):
        return instant.replace(tzinfo=None) + offset if instant else None

    earliest = shifted(start, timedelta(hours=-12))
    latest = shifted(end, timedelta(hours=14))

    branches = []
    for separator in ("T", " "):
        text = _TIME_TEXT % separator
        for low, high in _local_ranges(start, end):
            branches.append({"time": {**_text_range(low, high, separator), "$regex": f"^{text}$"}})
        for suffix, offset in _KNOWN_OFFSETS.items():
            limits = _text_range(shifted(start, offset), shifted(end, offset), separator)
            branches.append({"time": {**limits, "$regex": f"^{text}{suffix}$"}})
    # Any other dated text: the wide range is the best test there is, so keep it.
    known = f"{_TIME_TEXT % '[T ]'}({'|'.join(_KNOWN_OFFSETS)})?$"
    branches.append({"time": {"$regex": rf"^(?!{known})\d{{4}}-\d\d-\d\d"}})

    # A space sorts before "T", so these two limits cover both separators.
    wide = {**_text_range(earliest, None, " "), **_text_range(None, latest, "T")}
    return {"time": wide, "$or": branches}


def _day_start(text, days=0):
    """Start of the Jerusalem day `days` after the YYYY-MM-DD `text`, in UTC; None when empty."""
    if not text:
        return None
    # A date field sends years like 0002 while the year is being typed.
    day = min(max(date.fromisoformat(text), date(1900, 1, 1)), date(2200, 1, 1))
    day += timedelta(days=days)
    return datetime(day.year, day.month, day.day, tzinfo=TIMEZONE).astimezone(timezone.utc)


class MongoManager:
    def __init__(self):
        self.client = AsyncIOMotorClient(MONGO_URI) if MONGO_URI else None
        self.db = self.client[DB_NAME] if self.client is not None else None
        
        # Initialize Collections
        self.collections = {
            "missiles": self.db[COLLECTION_SALVO] if self.db is not None else None,
            "hostileAircraftIntrusion": self.db[COLLECTION_DRONE] if self.db is not None else None,
            "terroristInfiltration": self.db[COLLECTION_INFILTRATION] if self.db is not None else None,
            "earthQuake": self.db[COLLECTION_SEISMIC] if self.db is not None else None,
            "newsFlash": self.db[COLLECTION_NEWSFLASH] if self.db is not None else None,
        }
        self.event_logs = self.db[COLLECTION_LOGS] if self.db is not None else None
        self.push_subscriptions = self.db[COLLECTION_PUSH] if self.db is not None else None
        self._push_indexes_ensured = False
        self.telegram_posts = self.db[COLLECTION_POSTS] if self.db is not None else None
        self._post_index_ensured = False

    async def save_posts(self, channel, posts):
        """Store original channel posts [(id, text, posted_at)]. Raises on failure.

        posted_at must stay a datetime: MongoDB never expires a text date.
        """
        if self.telegram_posts is None or not posts:
            return
        received_at = datetime.now(timezone.utc)
        await self.telegram_posts.bulk_write([
            UpdateOne(
                {"_id": f"{channel}/{pid}"},
                {"$setOnInsert": {
                    "channel": channel, "post_id": pid, "text": text,
                    "posted_at": posted_at, "received_at": received_at,
                }},
                upsert=True,
            )
            for pid, text, posted_at in posts
        ], ordered=False)
        if not self._post_index_ensured:
            await self.telegram_posts.create_index(
                "posted_at", expireAfterSeconds=POST_RETENTION_DAYS * 86400
            )
            self._post_index_ensured = True

    async def ensure_push_indexes(self):
        if self._push_indexes_ensured or self.push_subscriptions is None:
            return
        try:
            await self.push_subscriptions.create_index("endpoint", unique=True)
            self._push_indexes_ensured = True
        except Exception as e:
            logger.warning(f"PUSH_INDEX_SKIP: {e}")

    async def save_alert(self, alert_type, payload):
        """Save a tactical alert to its respective collection."""
        collection = self.collections.get(alert_type)
        if collection is None:
            logger.warning(f"DB_SYNC_SKIPPED: Collection for {alert_type} not initialized.")
            return

        try:
            # v0.9.0: Ensure verified flag is preserved if not explicitly overwritten
            if "verified" not in payload:
                existing = await collection.find_one({"id": payload["id"]})
                if existing and existing.get("verified"):
                    payload["verified"] = True

            await collection.update_one(
                {"id": payload["id"]},
                {"$set": payload},
                upsert=True
            )
            
            merged_info = f" (Unified {len(payload['merged_ids'])} IDs)" if "merged_ids" in payload else ""
            logger.info(f"DB_SYNC_SUCCESS: {alert_type.capitalize()} {payload['id']} committed.{merged_info}")
        except Exception as e:
            logger.error(f"DB_SYNC_FAILURE: {e}")

    async def update_alert_origin(self, alert_type, alert_id, origin_name, origin_coords, verified=True):
        """Update the origin of an existing alert and mark as verified."""
        collection = self.collections.get(alert_type)
        if collection is None: return False
        
        try:
            # Update the main trajectories and origin metadata
            update_data = {
                "verified": verified,
                "trajectories.0.origin": origin_name,
                "trajectories.0.origin_coords": origin_coords,
                "trajectories.0.marker_coords": origin_coords,
                # Also update clusters if it's a unified one
                "clusters.0.origin": origin_name
            }
            
            result = await collection.update_one(
                {"id": alert_id},
                {"$set": update_data}
            )
            return result.modified_count > 0
        except Exception as e:
            logger.error(f"DB_UPDATE_FAILURE: {alert_id} - {e}")
            return False

    async def split_alert(self, alert_type, alert_id):
        """EXPERIMENTAL: Remove a merged alert. (Actual splitting logic handled by re-processor)."""
        collection = self.collections.get(alert_type)
        if collection is None: return False
        try:
            result = await collection.delete_one({"id": alert_id})
            return result.deleted_count > 0
        except Exception as e:
            logger.error(f"DB_DELETE_FAILURE: {alert_id} - {e}")
            return False

    @staticmethod
    def _updated_lifecycle_op(ts, timeline_entry, *, debounced=False):
        op = {"$set": {"last_update_time": ts}}
        if not debounced:
            op["$push"] = {"timeline": timeline_entry}
            op["$inc"] = {"updates_count": 1}
        return op

    async def get_archived_alert_ids(self, alert_ids):
        """Subset of alert_ids already saved in history, alone or inside a merged event."""
        found = set()
        if not alert_ids:
            return found
        wanted = set(alert_ids)
        query = {"$or": [{"id": {"$in": alert_ids}}, {"merged_ids": {"$in": alert_ids}}]}
        for collection in self.collections.values():
            if collection is None:
                continue
            try:
                async for doc in collection.find(query, {"id": 1, "merged_ids": 1}):
                    found |= wanted & {doc.get("id"), *(doc.get("merged_ids") or [])}
            except Exception as e:
                logger.error(f"DB_ARCHIVED_LOOKUP_FAILURE: {e}")
        return found

    async def log_event(self, event_id, a_type, status, data=None):
        """Non-blocking lifecycle logger. Upserts event documents in event_logs."""
        if self.event_logs is None:
            return
        
        ts = datetime.now(timezone.utc).isoformat()
        now_utc = datetime.now(timezone.utc)
        timeline_entry = {"status": status, "time": ts}
        
        if data:
            timeline_entry["cities"] = len(data.get("all_cities", []))
        
        try:
            if status == "UPDATED" and data:
                existing = await self.event_logs.find_one(
                    {"event_id": event_id},
                    {"city_count": 1, "timeline": {"$slice": -1}},
                )
                if existing:
                    new_count = len(data.get("all_cities", []))
                    if existing.get("city_count") == new_count:
                        last_entries = existing.get("timeline") or []
                        last_entry = last_entries[-1] if last_entries else None
                        debounced = False
                        if last_entry and last_entry.get("status") == "UPDATED":
                            try:
                                last_ts = datetime.fromisoformat(
                                    last_entry["time"].replace("Z", "+00:00")
                                )
                                debounced = (now_utc - last_ts).total_seconds() < 30
                            except (ValueError, TypeError):
                                debounced = False
                        await self.event_logs.update_one(
                            {"event_id": event_id},
                            self._updated_lifecycle_op(ts, timeline_entry, debounced=debounced),
                        )
                        label = "UPDATED (debounced)" if debounced else "UPDATED"
                        logger.info(f"LOG_EVENT: {event_id} -> {label}")
                        return

            if status == "DETECTED":
                # Create new lifecycle document
                city_list = [c.get("name", c) if isinstance(c, dict) else c for c in (data or {}).get("all_cities", [])]
                doc = {
                    "event_id": event_id,
                    "category": a_type,
                    "is_simulation": (data or {}).get("is_simulation", False),
                    "start_time": ts,
                    "last_update_time": ts,
                    "end_time": None,
                    "termination_reason": None,
                    "city_count": len(city_list),
                    "city_list": city_list,
                    "updates_count": 0,
                    "timeline": [timeline_entry]
                }
                await self.event_logs.update_one(
                    {"event_id": event_id},
                    {"$set": doc},
                    upsert=True
                )
            else:
                # Append lifecycle step to existing document
                update_fields = {"last_update_time": ts}
                
                if data:
                    city_list = [c.get("name", c) if isinstance(c, dict) else c for c in data.get("all_cities", [])]
                    update_fields["city_count"] = len(city_list)
                    update_fields["city_list"] = city_list
                
                if status == "UPDATED":
                    inc_fields = {"updates_count": 1}
                else:
                    inc_fields = {}
                
                if status in ("TIMEOUT", "END_SIGNAL", "PURGED"):
                    update_fields["end_time"] = ts
                    reason = status if status != "PURGED" else None
                    if reason:
                        update_fields["termination_reason"] = reason
                        timeline_entry["reason"] = reason
                
                update_op = {"$set": update_fields, "$push": {"timeline": timeline_entry}}
                if inc_fields:
                    update_op["$inc"] = inc_fields
                
                await self.event_logs.update_one(
                    {"event_id": event_id},
                    update_op
                )
            
            logger.info(f"LOG_EVENT: {event_id} -> {status}")
        except Exception as e:
            logger.error(f"LOG_EVENT_FAILURE: {event_id} {status} - {e}")

    def _archive_categories(self):
        return [
            name for name, coll in self.collections.items()
            if name != "newsFlash" and coll is not None
        ]

    def _history_time_query(self, hours, now=None):
        """
        "N": the last N hours, start included. "range:YYYY-MM-DD,YYYY-MM-DD": whole
        Jerusalem days, both included; either side may be empty. A date that cannot
        be read matches nothing, so no event outside the asked range is shown.
        """
        if not hours or hours == "all":
            return {}
        if hours.startswith("range:"):
            dates = hours.replace("range:", "").split(",")
            if len(dates) != 2:
                return {}
            try:
                return _time_window_query(_day_start(dates[0]), _day_start(dates[1], days=1))
            except ValueError:
                return {"time": {"$in": []}}
        try:
            now = now or datetime.now(timezone.utc)
            return _time_window_query(now.astimezone(timezone.utc) - timedelta(hours=int(hours)), None)
        except ValueError:
            return {}

    async def get_history(self, alert_type="missiles", limit=50, hours=None, offset=0, *, slim=False):
        """Retrieve archive for a specific threat category."""
        collection = self.collections.get(alert_type)
        if collection is None:
            return []
        try:
            from src.utils.history_slim import HISTORY_LIST_PROJECTION, slim_history_record

            query = self._history_time_query(hours)
            if slim:
                cursor = collection.find(query, HISTORY_LIST_PROJECTION)
            else:
                cursor = collection.find(query)
            cursor = cursor.sort("_id", -1).skip(max(0, int(offset))).limit(limit)
            history = await cursor.to_list(length=limit)
            for item in history:
                item.pop("_id", None)
            if slim:
                return [slim_history_record(item) for item in history]
            return history
        except Exception as e:
            logger.error(f"DB_FETCH_FAILURE for {alert_type}: {e}")
            return []

    async def get_history_page(
        self, alert_type="missiles", limit=50, hours=None, offset=0, *, slim=False,
    ):
        """Single-collection page with has_more via limit+1 fetch."""
        limit = max(1, min(1000, int(limit)))
        offset = max(0, int(offset))
        rows = await self.get_history(
            alert_type, limit=limit + 1, hours=hours, offset=offset, slim=slim,
        )
        has_more = len(rows) > limit
        return rows[:limit], has_more

    async def get_alert(self, alert_id, alert_type="missiles"):
        """Retrieve a single alert from the database by ID."""
        collection = self.collections.get(alert_type)
        if collection is None: return None
        try:
            doc = await collection.find_one({"id": alert_id})
            if doc: doc.pop("_id", None)
            return doc
        except Exception as e:
            logger.error(f"DB_FETCH_FAILURE for alert {alert_id}: {e}")
            return None

    async def find_history_event(self, event_id, category=None):
        """Full archive document by id; optional category skips cross-collection scan."""
        if category:
            return await self.get_alert(event_id, category)
        for alert_type in self.collections:
            doc = await self.get_alert(event_id, alert_type)
            if doc:
                return doc
        return None

    async def get_consolidated_history_page(self, limit=50, hours=None, offset=0, *, slim=False):
        """Operational archive page across categories (excludes newsFlash)."""
        import asyncio

        try:
            limit = max(1, min(1000, int(limit)))
            offset = max(0, int(offset))
            fetch_limit = limit + offset + 1
            categories = self._archive_categories()
            if not categories:
                return [], False

            tasks = [
                self.get_history(alert_type, limit=fetch_limit, hours=hours, offset=0, slim=slim)
                for alert_type in categories
            ]
            results = await asyncio.gather(*tasks)

            unified = []
            for res in results:
                unified.extend(res)

            unified.sort(key=lambda x: str(x.get("id", "")), reverse=True)
            page = unified[offset:offset + limit + 1]
            has_more = len(page) > limit
            return page[:limit], has_more
        except Exception as e:
            logger.error(f"DB_CONSOLIDATED_FETCH_FAILURE: {e}")
            return [], False

    async def get_consolidated_history(self, limit=50, hours=None, offset=0, *, slim=False):
        """Retrieve archive across operational categories, unified and sorted."""
        items, _has_more = await self.get_consolidated_history_page(
            limit, hours, offset, slim=slim,
        )
        return items

    async def get_training_export(self, alert_type="missiles", limit=5000):
        """Verified labels for scientist export (missiles by default)."""
        collection = self.collections.get(alert_type)
        if collection is None:
            return []
        try:
            query = {"verified": True, "trajectories.0": {"$exists": True}}
            cursor = collection.find(query).sort("id", -1).limit(limit)
            rows = await cursor.to_list(length=limit)
            export = []
            for doc in rows:
                doc.pop("_id", None)
                traj = (doc.get("trajectories") or [{}])[0]
                cities = doc.get("all_cities") or []
                areas = [c.get("area") for c in cities if c.get("area")]
                export.append({
                    "id": doc.get("id"),
                    "time": doc.get("time"),
                    "category": alert_type,
                    "manual_origin": doc.get("manual_origin") or traj.get("origin"),
                    "trajectory_origin": traj.get("origin"),
                    "city_count": len(cities),
                    "city_names": [c.get("name") for c in cities if c.get("name")],
                    "dominant_area": max(set(areas), key=areas.count) if areas else None,
                    "verified_at": doc.get("verified_at"),
                    "origin_ml_scores": doc.get("origin_ml_scores"),
                })
            return export
        except Exception as e:
            logger.error(f"TRAINING_EXPORT_FAILURE: {e}")
            return []

    async def get_verified_history(self, limit=1000):
        """Retrieve archive for verified alerts with valid trajectory data."""
        try:
            import asyncio
            query = {"verified": True, "trajectories.0": {"$exists": True}}
            tasks = [self.db[coll].find(query).limit(limit).to_list(length=limit) for coll in [COLLECTION_SALVO, COLLECTION_DRONE]]
            results = await asyncio.gather(*tasks)
            unified = []
            for res in results:
                for item in res:
                    item.pop("_id", None)
                    unified.append(item)
            return unified
        except Exception as e:
            logger.error(f"VERIFIED_FETCH_FAILURE: {e}")
            return []

    async def merge_alerts(self, alert_type, alert_ids, engine=None):
        """
        Consolidate multiple historical alerts into a single record.
        1. Fetch all original documents.
        2. Use the cluster merging logic to generate a unified Master.
        3. Save the Master and delete the originals.
        """
        from src.utils.cluster_utils import merge_event_group
        
        collection = self.collections.get(alert_type)
        if collection is None: return None
        
        try:
            # 1. Fetch original documents
            cursor = collection.find({"id": {"$in": alert_ids}})
            docs = await cursor.to_list(length=len(alert_ids))
            if not docs: return None
            
            # 2. Convert to active_events format for merge_event_group
            # merge_event_group expects { id: { "data": payload } }
            pseudo_active_events = {
                doc["id"]: {"data": doc, "category": alert_type} for doc in docs
            }
            
            # 3. Generate Master Payload
            master_payload = await merge_event_group(alert_ids, pseudo_active_events, engine)
            if not master_payload: return None
            
            # 4. Save Master and Delete Originals
            # We use save_alert which handles upsert correctly
            await self.save_alert(alert_type, master_payload)
            
            # Delete other IDs (all except the new Master ID)
            # Standard merge_event_group uses the first ID in sorted list as Master
            master_id = master_payload["id"]
            to_delete = [aid for aid in alert_ids if aid != master_id]
            
            if to_delete:
                await collection.delete_many({"id": {"$in": to_delete}})
                logger.info(f"DB_MERGE_CLEANUP: {len(to_delete)} original records purged.")
            
            master_payload.pop("_id", None)
            return master_payload
        except Exception as e:
            logger.error(f"DB_MERGE_FAILURE: {alert_ids} - {e}")
            return None

    async def get_push_subscription(self, endpoint):
        if self.push_subscriptions is None or not endpoint:
            return None
        doc = await self.push_subscriptions.find_one({"endpoint": endpoint})
        if doc:
            doc.pop("_id", None)
        return doc

    async def verify_push_client(self, endpoint, client_token):
        if not endpoint or not client_token:
            return False
        doc = await self.push_subscriptions.find_one(
            {"endpoint": endpoint, "client_token": client_token},
            projection={"_id": 1},
        )
        return doc is not None

    async def upsert_push_subscription(self, doc):
        if self.push_subscriptions is None:
            return False
        await self.ensure_push_indexes()
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).isoformat()
        set_fields = {
            "keys": doc["keys"],
            "scope": doc.get("scope", "all"),
            "radius_km": doc.get("radius_km", 10),
            "client_token": doc["client_token"],
            "updated_at": now,
        }
        if doc.get("location") is not None:
            set_fields["location"] = doc["location"]
        await self.push_subscriptions.update_one(
            {"endpoint": doc["endpoint"]},
            {
                "$set": set_fields,
                "$setOnInsert": {
                    "created_at": now,
                    "last_notified": doc.get("last_notified") or {},
                },
            },
            upsert=True,
        )
        return True

    async def list_push_subscriptions(self):
        if self.push_subscriptions is None:
            return []
        cursor = self.push_subscriptions.find({})
        return await cursor.to_list(length=5000)

    async def delete_push_subscription(self, endpoint):
        if self.push_subscriptions is None or not endpoint:
            return False
        result = await self.push_subscriptions.delete_one({"endpoint": endpoint})
        return result.deleted_count > 0

    async def update_push_location(self, endpoint, lat, lng):
        if self.push_subscriptions is None or not endpoint:
            return False
        from datetime import datetime, timezone
        result = await self.push_subscriptions.update_one(
            {"endpoint": endpoint},
            {
                "$set": {
                    "location": [lat, lng],
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }
            },
        )
        return result.matched_count > 0

    async def set_last_notified(self, endpoint, last_notified_map):
        if self.push_subscriptions is None:
            return
        await self.push_subscriptions.update_one(
            {"endpoint": endpoint},
            {"$set": {"last_notified": last_notified_map}},
        )
