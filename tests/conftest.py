"""Fixtures: a fake remote Home Assistant served over a real local websocket."""
from __future__ import annotations

import asyncio
import json

import pytest
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestServer
from pytest_homeassistant.common import MockConfigEntry

from custom_components.remote_homeassistant.const import DOMAIN

REMOTE_UUID = "0123456789abcdef0123456789abcdef"
TOKEN = "remote-token"


class FakeRemote:
    """Just enough of the Home Assistant websocket API for the integration."""

    def __init__(self) -> None:
        self.states: dict[str, dict] = {}
        self.service_calls: list[dict] = []
        self.connections: list[web.WebSocketResponse] = []
        self.connection_count = 0
        self.available = True
        self.answer_pings = True
        self.refuse_calls: str | None = None  # error message for call_service
        self._subscriptions: dict[web.WebSocketResponse, int] = {}
        app = web.Application()
        app.router.add_get("/api/remote_homeassistant/discovery", self._discovery)
        app.router.add_get("/api/websocket", self._websocket)
        app.router.add_get("/api/camera_proxy/{entity_id}", self._camera_proxy)
        self.server = TestServer(app, host="127.0.0.1")

    async def _discovery(self, request: web.Request) -> web.Response:
        if not self.available:
            return web.Response(status=503)
        return web.json_response(
            {
                "uuid": REMOTE_UUID,
                "location_name": "Garage",
                "ha_version": "2026.12.0",
                "installation_type": "test",
            }
        )

    async def _camera_proxy(self, request: web.Request) -> web.Response:
        if request.headers.get("Authorization") != f"Bearer {TOKEN}":
            return web.Response(status=401)
        return web.Response(
            body=f"jpeg of {request.match_info['entity_id']}".encode(),
            content_type="image/jpeg",
        )

    async def _websocket(self, request: web.Request) -> web.WebSocketResponse:
        if not self.available:
            raise web.HTTPServiceUnavailable
        ws = web.WebSocketResponse(autoping=self.answer_pings)
        await ws.prepare(request)
        await ws.send_json({"type": "auth_required"})
        if (await ws.receive_json()).get("access_token") != TOKEN:
            await ws.send_json({"type": "auth_invalid"})
            await ws.close()
            return ws
        await ws.send_json({"type": "auth_ok"})
        self.connections.append(ws)
        self.connection_count += 1
        try:
            async for raw in ws:
                if raw.type != WSMsgType.TEXT:
                    continue  # unanswered pings when answer_pings is False
                await self._handle(ws, json.loads(raw.data))
        finally:
            self.connections.remove(ws)
            self._subscriptions.pop(ws, None)
        return ws

    async def _handle(self, ws: web.WebSocketResponse, msg: dict) -> None:
        kind, msg_id = msg["type"], msg["id"]
        result = None
        if kind == "subscribe_events":
            if msg["event_type"] == "state_changed":
                self._subscriptions[ws] = msg_id
        elif kind == "get_states":
            result = [{"entity_id": e, **s} for e, s in self.states.items()]
        elif kind == "get_services":
            result = {}
        elif kind == "ping":
            await ws.send_json({"id": msg_id, "type": "pong"})
            return
        elif kind == "call_service":
            self.service_calls.append(msg)
            if self.refuse_calls:
                await ws.send_json(
                    {
                        "id": msg_id,
                        "type": "result",
                        "success": False,
                        "error": {"code": "home_assistant_error", "message": self.refuse_calls},
                    }
                )
                return
        await ws.send_json(
            {"id": msg_id, "type": "result", "success": True, "result": result}
        )

    async def push_event(self, data: dict) -> None:
        """Send a state_changed event to every subscribed connection."""
        for ws, sub_id in list(self._subscriptions.items()):
            await ws.send_json(
                {
                    "id": sub_id,
                    "type": "event",
                    "event": {
                        "event_type": "state_changed",
                        "data": data,
                        "context": {"id": "x", "user_id": None, "parent_id": None},
                    },
                }
            )

    async def set_state(self, entity_id: str, state: str, **attributes) -> None:
        self.states[entity_id] = {"state": state, "attributes": attributes}
        await self.push_event(
            {"entity_id": entity_id, "new_state": {"entity_id": entity_id, **self.states[entity_id]}}
        )

    async def drop(self) -> None:
        """Close every open connection, like a network cut."""
        for ws in list(self.connections):
            await ws.close()


@pytest.fixture
async def remote(socket_enabled):
    fake = FakeRemote()
    await fake.server.start_server()
    yield fake
    # hass is still running here: refuse reconnects, then hang up, or close() waits
    fake.available = False
    await fake.drop()
    await fake.server.close()


@pytest.fixture
def config_entry(remote: FakeRemote) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=REMOTE_UUID,
        title="Garage",
        data={
            "host": "127.0.0.1",
            "port": remote.server.port,
            "access_token": TOKEN,
            "secure": False,
            "verify_ssl": False,
            "max_message_size": 16 * 1024 * 1024,
        },
        options={"entity_prefix": "garage_", "service_prefix": "garage_"},
    )


async def wait_for(condition, timeout: float = 5) -> None:
    """Wait until condition() is true; the link uses real sockets."""
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.01)
