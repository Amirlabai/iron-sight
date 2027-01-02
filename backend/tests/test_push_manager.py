from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.services.push_manager import (
    MAX_LAST_NOTIFIED_ENTRIES,
    PushManager,
    _prune_last_notified,
)


class TestPruneLastNotified:
    def test_should_return_empty_dict_when_input_is_none(self):
        assert _prune_last_notified(None, {"a"}) == {}

    def test_should_drop_keys_not_in_active_alert_ids(self):
        last = {"a": "k1", "b": "k2", "c": "k3"}
        assert _prune_last_notified(last, {"a", "c"}) == {"a": "k1", "c": "k3"}

    def test_should_keep_only_last_entries_when_over_limit(self):
        last = {f"id{i}": f"k{i}" for i in range(MAX_LAST_NOTIFIED_ENTRIES + 10)}
        active = set(last.keys())
        pruned = _prune_last_notified(last, active)
        assert len(pruned) == MAX_LAST_NOTIFIED_ENTRIES
        assert f"id{MAX_LAST_NOTIFIED_ENTRIES + 9}" in pruned
        assert "id0" not in pruned


class TestPushManagerUpsert:
    @pytest.fixture
    def manager(self):
        db = MagicMock()
        db.db = MagicMock()
        db.get_push_subscription = AsyncMock(return_value=None)
        db.upsert_push_subscription = AsyncMock()
        mgr = PushManager(db)
        mgr._vapid_ready = True
        return mgr

    @pytest.mark.asyncio
    async def test_should_reject_when_not_configured(self):
        mgr = PushManager(MagicMock())
        mgr._vapid_ready = False
        ok, err, token = await mgr.upsert_subscription({})
        assert ok is False
        assert err == "Push service unavailable"
        assert token is None

    @pytest.mark.asyncio
    async def test_should_reject_invalid_subscription(self, manager):
        ok, err, token = await manager.upsert_subscription({"subscription": {}})
        assert ok is False
        assert err == "Invalid subscription"
        assert token is None

    @pytest.mark.asyncio
    async def test_should_reject_invalid_scope(self, manager):
        body = {
            "subscription": {
                "endpoint": "https://push.example/x",
                "keys": {"p256dh": "a", "auth": "b"},
            },
            "scope": "invalid",
        }
        ok, err, token = await manager.upsert_subscription(body)
        assert ok is False
        assert err == "Invalid scope"

    @pytest.mark.asyncio
    async def test_should_upsert_valid_subscription(self, manager):
        body = {
            "subscription": {
                "endpoint": "https://push.example/x",
                "keys": {"p256dh": "a", "auth": "b"},
            },
            "scope": "radius",
            "radius_km": 12,
            "location": {"lat": 32.0, "lng": 34.0},
        }
        ok, err, token = await manager.upsert_subscription(body)
        assert ok is True
        assert err is None
        assert isinstance(token, str)
        manager.db.upsert_push_subscription.assert_awaited_once()


class TestPushManagerNotify:
    @pytest.fixture
    def manager(self):
        db = MagicMock()
        db.db = MagicMock()
        db.list_push_subscriptions = AsyncMock(
            return_value=[
                {
                    "endpoint": "https://push.example/x",
                    "keys": {"p256dh": "a", "auth": "b"},
                    "scope": "all",
                    "radius_km": 10,
                    "location": None,
                    "last_notified": {},
                }
            ]
        )
        db.set_last_notified = AsyncMock()
        mgr = PushManager(db)
        mgr._vapid_ready = True
        return mgr

    @pytest.mark.asyncio
    async def test_skips_simulation_events(self, manager):
        with patch.object(manager, "_send_one", new_callable=AsyncMock) as send_mock:
            await manager.notify_matching_subscriptions([
                {
                    "id": "sim-1",
                    "is_simulation": True,
                    "category": "missiles",
                    "title": "Test Salvo",
                    "all_cities": [{"name": "Tel Aviv", "coords": [32.08, 34.78]}],
                }
            ])
            send_mock.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_sends_non_simulation_events(self, manager):
        with patch.object(manager, "_send_one", new_callable=AsyncMock) as send_mock:
            await manager.notify_matching_subscriptions([
                {
                    "id": "live-1",
                    "is_simulation": False,
                    "category": "missiles",
                    "title": "Live Salvo",
                    "all_cities": [{"name": "Tel Aviv", "coords": [32.08, 34.78]}],
                }
            ])
            send_mock.assert_awaited_once()

    @staticmethod
    def _merged(ids):
        """Merged broadcast event plus the raw alerts behind it. n-* is north, t-* is Tel Aviv."""
        towns = {
            mid: [{"name": mid, "coords": [33.0, 35.5] if mid.startswith("n") else [32.08, 34.78]}]
            for mid in ids
        }
        event = {
            "id": ids[0], "merged_ids": ids, "category": "missiles", "title": "Salvo",
            "all_cities": [c for t in towns.values() for c in t],
        }
        return [event], {mid: {"data": {"all_cities": t}} for mid, t in towns.items()}

    @pytest.mark.asyncio
    async def test_partial_clearance_does_not_renotify_but_new_alert_does(self, manager):
        with patch.object(manager, "_send_one", new_callable=AsyncMock) as send_mock:
            await manager.notify_matching_subscriptions(*self._merged(["t-1", "t-2"]))
            await manager.notify_matching_subscriptions(*self._merged(["t-1", "t-2"]))
            assert send_mock.await_count == 1
            await manager.notify_matching_subscriptions(*self._merged(["t-2"]))  # lead cleared
            assert send_mock.await_count == 1
            await manager.notify_matching_subscriptions(*self._merged(["t-2", "t-3"]))
            assert send_mock.await_count == 2

    @pytest.mark.asyncio
    async def test_radius_user_not_renotified_by_far_part_of_same_event(self, manager):
        sub = manager.db.list_push_subscriptions.return_value[0]
        sub.update(scope="radius", location=[32.08, 34.78])
        with patch.object(manager, "_send_one", new_callable=AsyncMock) as send_mock:
            await manager.notify_matching_subscriptions(*self._merged(["t-1"]))
            await manager.notify_matching_subscriptions(*self._merged(["t-1", "n-2"]))
            assert send_mock.await_count == 1
            await manager.notify_matching_subscriptions(*self._merged(["t-1", "n-2", "t-3"]))
            assert send_mock.await_count == 2
