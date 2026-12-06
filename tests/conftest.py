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
        self.issues: list[dict] = []
        self.translations: dict[str, str] = {}
        self.fixed: list[str] = []
        self._fixing: dict[str, str] = {}  # flow_id -> issue_id
        self._subscriptions: dict[web.WebSocketResponse, dict[str, int]] = {}
        app = web.Application()
        app.router.add_get("/api/remote_homeassistant/discovery", self._discovery)
        app.router.add_get("/api/websocket", self._websocket)
        app.router.add_get("/api/camera_proxy/{entity_id}", self._camera_proxy)
        app.router.add_post("/api/repairs/issues/fix", self._fix_start)
        app.router.add_post("/api/repairs/issues/fix/{flow_id}", self._fix_confirm)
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

    async def _fix_start(self, request: web.Request) -> web.Response:
        if request.headers.get("Authorization") != f"Bearer {TOKEN}":
            return web.Response(status=401)
        flow_id = f"flow-{len(self._fixing)}"
        self._fixing[flow_id] = (await request.json())["issue_id"]
        return web.json_response(
            {"type": "form", "flow_id": flow_id, "step_id": "confirm", "data_schema": []}
        )

    async def _fix_confirm(self, request: web.Request) -> web.Response:
        issue_id = self._fixing.pop(request.match_info["flow_id"])
        self.fixed.append(issue_id)
        self.issues = [i for i in self.issues if i["issue_id"] != issue_id]
        await self.push_event({"action": "remove"}, "repairs_issue_registry_updated")
        return web.json_response({"type": "create_entry", "flow_id": request.match_info["flow_id"]})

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
            self._subscriptions.setdefault(ws, {})[msg["event_type"]] = msg_id
        elif kind == "get_states":
            result = [{"entity_id": e, **s} for e, s in self.states.items()]
        elif kind == "get_services":
            result = {}
        elif kind == "repairs/list_issues":
            result = {"issues": self.issues}
        elif kind == "frontend/get_translations":
            result = {"resources": self.translations}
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

    async def push_event(self, data: dict, event_type: str = "state_changed") -> None:
        """Send an event to every connection subscribed to it."""
        for ws, subscriptions in list(self._subscriptions.items()):
            if (sub_id := subscriptions.get(event_type)) is None:
                continue
            await ws.send_json(
                {
                    "id": sub_id,
                    "type": "event",
                    "event": {
                        "event_type": event_type,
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
