"""What a dashboard receives when it connects to /ws, and after a server restart."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

from aiohttp.test_utils import TestClient, TestServer

import src.api.ws_manager as ws_module
from src.api.ws_manager import WebSocketManager

ALERT = {"end_time": None}
HISTORY = {"type": "history_sync", "data": [], "has_more": False, "version": "test"}
OPERATIONAL = {"type": "health_status", "status": "OPERATIONAL"}
DEGRADED = {"type": "health_status", "status": "DEGRADED"}


def _list(*ids):
    return {"type": "multi_alert", "events": [{"id": i} for i in ids]}


def _manager(monkeypatch, *active_ids, history=None):
    async def build(active_events, *_args, **_kwargs):
        return [{"id": i} for i, ev in active_events.items() if ev["end_time"] is None]

    monkeypatch.setattr(ws_module, "build_merged_payloads", build)
    db = MagicMock()
    db.get_consolidated_history_page = history or AsyncMock(return_value=([], False))
    manager = WebSocketManager(db, engine=MagicMock(), version="test")
    manager.active_events = {i: ALERT for i in active_ids}
    return manager


async def _drain(socket):
    """Every message that arrives until the socket is quiet."""
    messages = []
    while True:
        try:
            messages.append(await socket.receive_json(timeout=0.2))
        except asyncio.TimeoutError:
            return messages


async def _on_connect(manager):
    async with TestClient(TestServer(manager.app)) as client:
        async with client.ws_connect("/ws") as socket:
            return await _drain(socket)


async def test_no_list_on_connect_before_the_source_was_read(monkeypatch):
    """A restarted server does not know yet: an empty list would clear real alerts."""
    assert await _on_connect(_manager(monkeypatch)) == [HISTORY]


async def test_degraded_health_does_not_release_the_empty_list(monkeypatch):
    manager = _manager(monkeypatch)
    async with TestClient(TestServer(manager.app)) as client:
        async with client.ws_connect("/ws") as socket:
            await _drain(socket)
            await manager.broadcast(DEGRADED)
            assert await _drain(socket) == [DEGRADED]
    assert await _on_connect(manager) == [HISTORY]


async def test_first_operational_health_sends_the_empty_list_once(monkeypatch):
    manager = _manager(monkeypatch)
    async with TestClient(TestServer(manager.app)) as client:
        async with client.ws_connect("/ws") as socket:
            await _drain(socket)
            await manager.broadcast(OPERATIONAL)
            assert await _drain(socket) == [_list(), OPERATIONAL]
            await manager.broadcast(OPERATIONAL)
            assert await _drain(socket) == [OPERATIONAL]


async def test_empty_list_on_connect_after_the_source_was_read(monkeypatch):
    """Also when nobody was connected at the first read."""
    manager = _manager(monkeypatch)
    await manager.broadcast(OPERATIONAL)
    assert await _on_connect(manager) == [_list(), HISTORY]


async def test_empty_list_on_connect_when_every_event_has_ended(monkeypatch):
    manager = _manager(monkeypatch)
    await manager.broadcast(OPERATIONAL)
    manager.active_events = {"a1": {"end_time": 1}}
    assert await _on_connect(manager) == [_list(), HISTORY]


async def test_restored_alerts_are_never_preceded_by_an_empty_list(monkeypatch):
    manager = _manager(monkeypatch)
    async with TestClient(TestServer(manager.app)) as client:
        async with client.ws_connect("/ws") as socket:
            await _drain(socket)
            manager.active_events = {"a1": ALERT}
            await manager.broadcast(_list("a1"))
            await manager.broadcast(OPERATIONAL)
            assert await _drain(socket) == [_list("a1"), OPERATIONAL]


async def test_active_alerts_are_sent_on_connect_before_and_after_the_first_read(monkeypatch):
    manager = _manager(monkeypatch, "a1")
    assert await _on_connect(manager) == [_list("a1"), HISTORY]
    await manager.broadcast(OPERATIONAL)
    assert await _on_connect(manager) == [_list("a1"), HISTORY]


async def test_active_alerts_are_sent_even_when_history_fails(monkeypatch):
    manager = _manager(monkeypatch, "a1", history=AsyncMock(side_effect=RuntimeError("down")))
    assert await _on_connect(manager) == [_list("a1")]


async def test_history_is_sent_even_when_building_the_list_fails(monkeypatch, caplog):
    manager = _manager(monkeypatch, "a1")
    monkeypatch.setattr(
        ws_module, "build_merged_payloads", AsyncMock(side_effect=RuntimeError("bad event"))
    )
    assert await _on_connect(manager) == [HISTORY]
    assert "bad event" in caplog.text


async def test_alert_that_arrives_while_the_list_is_built_is_not_lost(monkeypatch):
    """An outdated list must not go out after the broadcast of a newer one."""
    manager = _manager(monkeypatch, "a1")

    async def build(active_events, *_args, **_kwargs):
        ids = list(active_events)
        if ids == ["a1"]:
            manager.active_events = {"a1": ALERT, "a2": ALERT}
            await manager.broadcast(_list("a1", "a2"))
        return [{"id": i} for i in ids]

    monkeypatch.setattr(ws_module, "build_merged_payloads", build)
    messages = await _on_connect(manager)
    assert [m for m in messages if m["type"] == "multi_alert"][-1] == _list("a1", "a2")


async def test_connects_reuse_the_broadcast_list_until_the_alerts_change(monkeypatch):
    """Many dashboards reconnect together: one build each would stall the server."""
    manager = _manager(monkeypatch, "a1")
    builds = []

    async def build(active_events, *_args, **_kwargs):
        builds.append(list(active_events))
        return [{"id": i, "built": True} for i in active_events]

    monkeypatch.setattr(ws_module, "build_merged_payloads", build)
    await manager.broadcast(_list("a1"))  # also remembered when nobody is connected
    for _ in range(3):
        assert await _on_connect(manager) == [_list("a1"), HISTORY]
    assert builds == []

    # Changed, not broadcast yet: the remembered list is outdated.
    manager.active_events = {"a1": ALERT, "a2": ALERT}
    messages = await _on_connect(manager)
    assert [e["id"] for e in messages[0]["events"]] == ["a1", "a2"]
    assert builds == [["a1", "a2"]]

    await manager.broadcast(_list("a1", "a2"))
    assert await _on_connect(manager) == [_list("a1", "a2"), HISTORY]
    assert len(builds) == 1


async def test_remembered_list_is_not_used_after_the_alerts_end(monkeypatch):
    manager = _manager(monkeypatch, "a1")
    await manager.broadcast(_list("a1"))
    await manager.broadcast(OPERATIONAL)
    manager.active_events = {}
    assert await _on_connect(manager) == [_list(), HISTORY]
