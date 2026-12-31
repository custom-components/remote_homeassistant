"""Fixtures: a fake remote Home Assistant served over a real local websocket.

The remote instance is usually far away and cannot be restarted by hand, so
the tests drive the link the way the field does: drops, a remote that stays
down, a silent link, a revoked token, messages the integration does not expect.
"""
from __future__ import annotations

import asyncio
import json
from collections import Counter

import pycares
import pytest
from aiohttp import ClientWebSocketResponse, WSMsgType, web
from aiohttp.test_utils import TestServer
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entityfilter import INCLUDE_EXCLUDE_FILTER_SCHEMA
from homeassistant.helpers.service import SERVICE_DESCRIPTION_CACHE

try:  # pytest-homeassistant (Home Assistant 2026.11 and later)
    from pytest_homeassistant.common import MockConfigEntry
except ImportError:  # pytest-homeassistant-custom-component (older Home Assistant)
    from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.remote_homeassistant import connection as link_module
from custom_components.remote_homeassistant.const import DOMAIN

REMOTE_UUID = "0123456789abcdef0123456789abcdef"
TOKEN = "remote-token"


class FakeRemote:
    """Just enough of the Home Assistant websocket API for the integration.

    It answers as a recent Home Assistant does. A command in unknown_commands is
    refused as by an older one: with subscribe_entities and the registries in it,
    only what every version since 0.111 answers is left.
    """

    def __init__(self) -> None:
        self.uuid = REMOTE_UUID
        self.states: dict[str, dict] = {}
        self.services: dict[str, dict] = {}
        self.service_calls: list[dict] = []
        self.connections: list[web.WebSocketResponse] = []
        self.connection_count = 0
        self.discovery_count = 0
        self.available = True
        self.discovery_status = 200  # 404: integration missing on the remote
        self.integration_version: str | None = None  # sent from 4.7 on
        self.answer_html = False  # a login page or a proxy answering instead of Home Assistant
        self.camera_requests: list[web.Request] = []
        self.camera_status = 200
        self.camera_content_type = "image/jpeg"
        self.camera_delay = 0.0  # seconds the remote takes to answer an image
        self.answer_pings = True  # websocket pings, which aiohttp sends as the link's heartbeat
        self.answer_states = True
        self.refuse_states = False
        self.discovery_hangs = False  # a remote that accepts the connection and never answers
        self.admin_only_events: set[str] = set()  # refused, as to the token of a non-admin user
        self.discovery_body = None  # anything else than the usual answer
        self.websocket_token = TOKEN
        self.websocket_hello = "auth_required"
        self.is_admin = True  # the user of the token
        self.refuse_calls: str | None = None  # error message for call_service
        self.answer_calls = True  # False: a call_service is received and never answered
        self._subscriptions: dict[web.WebSocketResponse, dict[str, int]] = {}
        self.unknown_commands: set[str] = set()
        self.received: Counter[str] = Counter()  # commands, by type
        self.entity_filters: list[dict] = []  # include/exclude of each subscribe_entities
        self._entity_subscriptions: dict[web.WebSocketResponse, tuple[int, object]] = {}
        self.silent_commands: set[str] = set()
        self.entity_categories = {}
        self.registry_details: list[dict] = []
        self.registry_entities: list[dict] = []  # as list_for_display: ei, di, ai, lb
        self.registry_unique_ids: dict[str, str] = {}  # entity_id -> unique ID, as get_entries tells it
        self.asked_about: list[str] = []  # the entity IDs of these commands
        self.registry_ids: dict[str, str] = {}  # entity_id -> id of its entry, kept when it is renamed; same command
        self.registry_options: dict[str, dict] = {}  # entity_id -> options of its entry; same command
        self.devices: list[dict] = []  # id, area_id, labels
        self.labels: dict[str, str] = {}  # label_id -> name
        self.areas: dict[str, str] = {}  # area_id -> name
        self.issues: list[dict] = []  # as repairs/list_issues answers them
        self.issue_texts: dict[str, str] = {}  # frontend/get_translations resources of the issues category
        self.fix_steps: list[dict] = []  # answers of the repair fix flow, one per POST, as the REST API gives them
        self.fix_requests: list[tuple[str, str, object]] = []  # method, path, JSON body
        self.fix_status = 200  # 401: a token of a non-admin user
        app = web.Application()
        app.router.add_get("/api/remote_homeassistant/discovery", self._discovery)
        app.router.add_get("/api/websocket", self._websocket)
        app.router.add_get("/api/camera_proxy/{entity_id}", self._camera_proxy)
        app.router.add_post("/api/repairs/issues/fix", self._fix)
        app.router.add_route("*", "/api/repairs/issues/fix/{flow_id}", self._fix)
        self.server = TestServer(app, host="127.0.0.1")

    async def _discovery(self, request: web.Request) -> web.Response:
        self.discovery_count += 1
        if self.discovery_hangs:
            await asyncio.Event().wait()  # cancelled when the server closes
        if not self.available:
            return web.Response(status=503)
        if request.headers.get("Authorization") != f"Bearer {TOKEN}":
            return web.Response(status=401)
        if self.discovery_status != 200:
            return web.Response(status=self.discovery_status)
        if self.answer_html:
            return web.Response(text="<html>Log in</html>", content_type="text/html")
        if self.discovery_body is not None:
            return web.json_response(self.discovery_body)
        info = {
            "uuid": self.uuid,
            "location_name": "Garage",
            "ha_version": "2024.1.0",
            "installation_type": "Home Assistant OS",
        }
        if self.integration_version:
            info["integration_version"] = self.integration_version
        return web.json_response(info)

    async def _camera_proxy(self, request: web.Request) -> web.Response:
        self.camera_requests.append(request)
        await asyncio.sleep(self.camera_delay)
        if request.headers.get("Authorization") != f"Bearer {TOKEN}":
            return web.Response(status=401)
        if self.camera_status != 200:
            return web.Response(status=self.camera_status)
        return web.Response(body=f"jpeg of {request.match_info['entity_id']}".encode(), content_type=self.camera_content_type)

    async def _fix(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else None
        self.fix_requests.append((request.method, request.path, body))
        if request.headers.get("Authorization") != f"Bearer {TOKEN}" or self.fix_status != 200:
            return web.Response(status=401 if self.fix_status == 200 else self.fix_status)
        if request.method == "DELETE":
            return web.json_response({"message": "Flow aborted"})
        return web.json_response({"flow_id": "f1", "handler": "marketplace", **self.fix_steps.pop(0)})

    async def _websocket(self, request: web.Request) -> web.WebSocketResponse:
        if not self.available:
            raise web.HTTPServiceUnavailable
        ws = web.WebSocketResponse(autoping=False)  # pings are answered by hand, to be able not to
        await ws.prepare(request)
        await ws.send_json({"type": self.websocket_hello})
        if (await ws.receive_json()).get("access_token") != self.websocket_token:
            await ws.send_json({"type": "auth_invalid", "message": "Invalid access token"})
            await ws.close()
            return ws
        await ws.send_json({"type": "auth_ok"})
        self.connections.append(ws)
        self.connection_count += 1
        try:
            async for raw in ws:
                if raw.type == WSMsgType.TEXT:
                    await self._handle(ws, json.loads(raw.data))
                elif raw.type == WSMsgType.PING and self.answer_pings:
                    await ws.pong(raw.data)
        finally:
            self.connections.remove(ws)
            self._subscriptions.pop(ws, None)
            self._entity_subscriptions.pop(ws, None)
        return ws

    async def _handle(self, ws: web.WebSocketResponse, msg: dict) -> None:
        kind, msg_id = msg["type"], msg["id"]
        self.received[kind] += 1
        self.asked_about += msg["entity_ids"] if kind == "config/entity_registry/get_entries" else []
        result = None
        if kind in self.silent_commands:
            return
        if kind in self.unknown_commands:
            await ws.send_json({"id": msg_id, "type": "result", "success": False,
                                "error": {"code": "unknown_command", "message": "Unknown command."}})
            return
        if kind == "subscribe_entities":
            given = {side: msg[side] for side in ("include", "exclude") if side in msg}
            self.entity_filters.append(given)
            entity_filter = INCLUDE_EXCLUDE_FILTER_SCHEMA(given)
            self._entity_subscriptions[ws] = (msg_id, entity_filter)
            await ws.send_json({"id": msg_id, "type": "result", "success": True, "result": None})
            added = {e: self._short(s) for e, s in self.states.items() if entity_filter(e)}
            await ws.send_json({"id": msg_id, "type": "event", "event": {"a": added}})
            return
        if kind == "unsubscribe_events":
            if self._entity_subscriptions.get(ws, (None,))[0] == msg["subscription"]:
                del self._entity_subscriptions[ws]
            subscriptions = self._subscriptions.get(ws, {})
            for event_type in [t for t, i in subscriptions.items() if i == msg["subscription"]]:
                del subscriptions[event_type]
        elif kind == "config/entity_registry/list_for_display":
            result = {"entity_categories": self.entity_categories, "entities": self.registry_entities}
        elif kind == "config/entity_registry/list":
            result = self.registry_details
        elif kind == "config/entity_registry/get_entries":
            result = {
                e: {"entity_id": e, "id": self.registry_ids.get(e), "unique_id": self.registry_unique_ids.get(e),
                    "options": self.registry_options.get(e, {})}
                if e in self.registry_ids or e in self.registry_unique_ids else None for e in msg["entity_ids"]
            }
        elif kind == "config/device_registry/list":
            result = self.devices
        elif kind == "config/label_registry/list":
            result = [{"label_id": label_id, "name": name} for label_id, name in self.labels.items()]
        elif kind == "config/area_registry/list":
            result = [{"area_id": area_id, "name": name} for area_id, name in self.areas.items()]
        elif kind == "repairs/list_issues":
            result = {"issues": self.issues}
        elif kind == "frontend/get_translations":
            result = {"resources": self.issue_texts}
        elif kind == "subscribe_events":
            if msg["event_type"] in self.admin_only_events:
                await ws.send_json({"id": msg_id, "type": "result", "success": False,
                                    "error": {"code": "unauthorized", "message": "Unauthorized"}})
                return
            self._subscriptions.setdefault(ws, {})[msg["event_type"]] = msg_id
        elif kind == "get_states":
            if not self.answer_states:
                return
            if self.refuse_states:
                await ws.send_json({"id": msg_id, "type": "result", "success": False,
                                    "error": {"code": "unknown_error", "message": "Unknown error"}})
                return
            result = [{"entity_id": e, **s} for e, s in self.states.items()]
        elif kind == "get_services":
            result = self.services
        elif kind == "auth/current_user":
            result = {"id": "u1", "name": "Link", "is_owner": False, "is_admin": self.is_admin}
        elif kind in ("call_service", "execute_script"):
            if kind == "execute_script":  # as its scripts do: finds an entity by the id of its registry entry
                (step,) = msg["sequence"]
                names = {entry_id: name for name, entry_id in self.registry_ids.items()}
                targets = [names.get(target, target) for target in step["target"]["entity_id"]]
                error = None if self.is_admin else {"code": "unauthorized", "message": "Unauthorized"}
                if gone := [target for target in targets if "." not in target]:
                    error = {"code": "home_assistant_error", "message": f"Template rendered invalid entity IDs: {gone}"}
                if error:
                    await ws.send_json({"id": msg_id, "type": "result", "success": False, "error": error})
                    return
                assert step["data"] == "{{ data }}"
                domain, service = step["service"].split(".")
                msg = {"id": msg_id, "type": kind, "domain": domain, "service": service,
                       "service_data": {**msg["variables"]["data"], "entity_id": targets}}
            self.service_calls.append(msg)
            if not self.answer_calls:
                return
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
        await ws.send_json({"id": msg_id, "type": "result", "success": True, "result": result})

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
                        "origin": "LOCAL",
                        "time_fired": "2026-12-06T12:00:00+00:00",
                        "context": {"id": "c1", "user_id": None, "parent_id": None},
                    },
                }
            )

    @staticmethod
    def _short(state: dict) -> dict:
        """A state as subscribe_entities sends it."""
        return {"s": state["state"], "a": state["attributes"], "c": "c1", "lc": 1765022400.0}

    async def push_entities(self, entity_id: str, event: dict) -> None:
        """Send a subscribe_entities event to every connection whose filter lets entity_id through."""
        for ws, (sub_id, entity_filter) in list(self._entity_subscriptions.items()):
            if entity_filter(entity_id):
                await ws.send_json({"id": sub_id, "type": "event", "event": event})

    async def set_state(self, remote_entity_id: str, state: str, **attributes) -> None:
        """Change a state on the remote, as its state machine would announce it."""
        old = self.states.get(remote_entity_id)
        self.states[remote_entity_id] = {"state": state, "attributes": attributes}
        await self.push_event(
            {"entity_id": remote_entity_id, "new_state": {"entity_id": remote_entity_id, **self.states[remote_entity_id]}}
        )
        if old is None:
            await self.push_entities(remote_entity_id, {"a": {remote_entity_id: self._short(self.states[remote_entity_id])}})
            return
        added = {}
        if old["state"] != state:
            added["s"] = state
        if changed := {k: v for k, v in attributes.items() if k not in old["attributes"] or old["attributes"][k] != v}:
            added["a"] = changed
        diff = {"+": added}
        if removed := [k for k in old["attributes"] if k not in attributes]:
            diff["-"] = {"a": removed}
        await self.push_entities(remote_entity_id, {"c": {remote_entity_id: diff}})

    async def remove_state(self, entity_id: str) -> None:
        """Remove an entity on the remote."""
        del self.states[entity_id]
        await self.push_event({"entity_id": entity_id, "old_state": None, "new_state": None})
        await self.push_entities(entity_id, {"r": [entity_id]})

    async def send_raw(self, payload: dict) -> None:
        """Send any message to every open connection."""
        for ws in list(self.connections):
            await ws.send_json(payload)

    async def drop(self) -> None:
        """Close every open connection, like a network cut."""
        for ws in list(self.connections):
            await ws.close()


class _FastAsyncio:
    """asyncio as seen by the integration, with its 10 s and 20 s waits cut short."""

    def __getattr__(self, name):
        return getattr(asyncio, name)

    @staticmethod
    async def sleep(delay, result=None):
        return await asyncio.sleep(min(delay, 0.05), result)


@pytest.fixture(scope="session", autouse=True)
def pycares_shutdown_thread():
    """Start the thread pycares 4.9 and later keeps to destroy its channels, before the first test.

    It starts with the first DNS resolver, and the test plugin of Home Assistant 2024.12
    fails the test in which a thread appears. Later plugins allow this one.
    """
    pycares.Channel()


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Load custom_components/: automatic since 2026.11, opt-in before."""
    yield


@pytest.fixture(autouse=True)
def fast_waits(monkeypatch):
    """Retry and heartbeat delays in milliseconds instead of seconds."""
    monkeypatch.setattr(link_module, "asyncio", _FastAsyncio())
    monkeypatch.setattr(link_module, "HEARTBEAT", 0.3)


@pytest.fixture(autouse=True)
def service_description_cache(hass):
    """Home Assistant creates this cache once something asks for service descriptions.

    A running instance with a browser open has it; the case without it is
    tested on its own.
    """
    hass.data.setdefault(SERVICE_DESCRIPTION_CACHE, {})


@pytest.fixture
async def remote(hass, socket_enabled, request):
    fake = FakeRemote()
    await fake.server.start_server()
    yield fake
    # Unload while the remote still answers, as a user removing the integration would.
    for entry in hass.config_entries.async_entries(DOMAIN):
        await hass.config_entries.async_unload(entry.entry_id)
    if request.node.get_closest_marker("xfail"):
        # A known bug can leave the retry loop running; the teardown checks the rest.
        await cancel_retry_loops()
    fake.available = False
    await fake.drop()
    await fake.server.close()
    await _heartbeat_timers_done()


async def _heartbeat_timers_done() -> None:
    """A websocket closed from our side re-arms its ping timer once, when the remote's
    close frame comes in. Harmless (it fires on a closed socket), but Home Assistant's
    test plugin refuses timers left behind."""
    def pending():
        return [
            handle for handle in asyncio.get_running_loop()._scheduled
            if not handle.cancelled() and isinstance(getattr(handle._callback, "__self__", None), ClientWebSocketResponse)
        ]

    async with asyncio.timeout(3):
        while pending():
            await asyncio.sleep(0.05)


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


async def setup_entry(hass, entry: MockConfigEntry) -> None:
    if hass.config_entries.async_get_entry(entry.entry_id) is None:
        entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)


def connection_state(hass) -> str | None:
    """State of the connection sensor the integration adds for each remote."""
    entity_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, REMOTE_UUID)
    state = hass.states.get(entity_id) if entity_id else None
    return state.state if state else None


def state_of(hass, entity_id: str) -> str | None:
    """State of an entity, or None while it does not exist."""
    state = hass.states.get(entity_id)
    return state.state if state else None


async def cancel_retry_loops() -> None:
    """Stop RemoteConnection._run loops left running."""
    loops = [
        t for t in asyncio.all_tasks()
        if "RemoteConnection._run" in getattr(t.get_coro(), "__qualname__", "")
    ]
    for task in loops:
        task.cancel()
    await asyncio.gather(*loops, return_exceptions=True)


async def wait_for(condition, timeout: float = 5) -> None:
    """Wait until condition() is true; the link uses real sockets."""
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.01)
