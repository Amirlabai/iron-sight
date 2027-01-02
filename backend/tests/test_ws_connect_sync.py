"""What a dashboard receives when it connects to /ws."""

from unittest.mock import AsyncMock, MagicMock

from aiohttp.test_utils import TestClient, TestServer

import src.api.ws_manager as ws_module
from src.api.ws_manager import WebSocketManager


def _manager(history=None):
    db = MagicMock()
    db.get_consolidated_history_page = history or AsyncMock(return_value=([], False))
    return WebSocketManager(db, engine=MagicMock(), version="test")


async def _receive_on_connect(manager, count):
    async with TestClient(TestServer(manager.app)) as client:
        async with client.ws_connect("/ws") as socket:
            return [await socket.receive_json(timeout=2) for _ in range(count)]


def _by_type(messages, message_type):
    return [m for m in messages if m["type"] == message_type]


async def test_connect_without_active_events_sends_an_empty_alert_list():
    messages = await _receive_on_connect(_manager(), 2)

    assert _by_type(messages, "multi_alert") == [{"type": "multi_alert", "events": []}]
    assert len(_by_type(messages, "history_sync")) == 1


async def test_connect_sends_an_empty_list_when_every_event_has_ended(monkeypatch):
    monkeypatch.setattr(ws_module, "build_merged_payloads", AsyncMock(return_value=[]))
    manager = _manager()
    manager.active_events = {"a1": {"end_time": 1}}

    messages = await _receive_on_connect(manager, 2)

    assert _by_type(messages, "multi_alert") == [{"type": "multi_alert", "events": []}]


async def test_active_alerts_are_sent_even_when_history_fails(monkeypatch):
    monkeypatch.setattr(ws_module, "build_merged_payloads", AsyncMock(return_value=[{"id": "a1"}]))
    manager = _manager(AsyncMock(side_effect=RuntimeError("history is down")))
    manager.active_events = {"a1": {"end_time": None}}

    messages = await _receive_on_connect(manager, 1)

    assert messages == [{"type": "multi_alert", "events": [{"id": "a1"}]}]


async def test_alert_that_arrives_while_the_list_is_built_is_not_lost(monkeypatch):
    """An outdated list must not go out after the broadcast of a newer one."""
    manager = _manager()
    manager.active_events = {"a1": {"end_time": None}}

    async def build(active_events, *_args, **_kwargs):
        ids = list(active_events)
        if ids == ["a1"]:
            manager.active_events = {"a1": {"end_time": None}, "a2": {"end_time": None}}
            await manager.broadcast({"type": "multi_alert", "events": [{"id": "a1"}, {"id": "a2"}]})
        return [{"id": i} for i in ids]

    monkeypatch.setattr(ws_module, "build_merged_payloads", build)

    messages = await _receive_on_connect(manager, 3)

    assert _by_type(messages, "multi_alert")[-1]["events"] == [{"id": "a1"}, {"id": "a2"}]
