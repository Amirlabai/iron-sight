"""Protected routes refuse every request without the correct key, also when no key is configured."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp.test_utils import TestClient, TestServer

from src.api.ws_manager import WebSocketManager

PROTECTED = [
    ("POST", "/api/history/update"),
    ("POST", "/api/history/split"),
    ("POST", "/api/history/merge"),
    ("POST", "/api/history/suggest-origin"),
    ("POST", "/api/history/project-entry"),
    ("POST", "/api/origin/replay"),
    ("GET", "/api/history/training-export"),
    ("POST", "/api/calibrate"),
]


def _manager():
    db = MagicMock(
        split_alert=AsyncMock(return_value=True),
        get_training_export=AsyncMock(return_value=[]),
        get_consolidated_history=AsyncMock(return_value=[]),
        get_consolidated_history_page=AsyncMock(return_value=([], False)),
    )
    return WebSocketManager(db, MagicMock(), "test"), db


@pytest.mark.asyncio
@pytest.mark.parametrize("configured, sent", [
    (None, None), ("", ""), (None, "any-key"), ("", "undefined"),
    ("right-key", None), ("right-key", ""), ("right-key", "wrong-key"), ("right-key", "מפתח"),
])
async def test_refused_without_the_correct_key(configured, sent):
    manager, db = _manager()
    headers = {} if sent is None else {"X-Mission-Key": sent}
    with patch("src.api.mission_auth.MISSION_KEY", configured):
        async with TestClient(TestServer(manager.app)) as client:
            for method, path in PROTECTED:
                resp = await client.request(
                    method, path, headers=headers,
                    json={"id": "1", "category": "missiles"} if method == "POST" else None,
                )
                assert resp.status == 401, path
    db.split_alert.assert_not_awaited()
    db.get_training_export.assert_not_awaited()


@pytest.mark.asyncio
async def test_correct_key_passes_and_public_routes_need_no_key():
    manager, db = _manager()
    headers = {"X-Mission-Key": "right-key"}
    with patch("src.api.mission_auth.MISSION_KEY", "right-key"):
        async with TestClient(TestServer(manager.app)) as client:
            for method, path in PROTECTED:
                resp = await client.request(
                    method, path, headers=headers,
                    json={"id": "1", "category": "missiles"} if path.endswith("/split") else
                    ({} if method == "POST" else None),
                )
                assert resp.status != 401, path
            db.split_alert.assert_awaited_once_with("missiles", "1")
            db.get_training_export.assert_awaited_once()
            assert (await client.get("/api/history")).status == 200
            assert (await client.get("/")).status == 200
