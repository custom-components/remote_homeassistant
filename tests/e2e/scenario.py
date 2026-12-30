"""End-to-end check with two real Home Assistant instances in containers (run by .github/workflows/e2e.yaml).

The unit tests use a fake remote; this one runs the integration against the real websocket API of the
oldest and the newest Home Assistant, the way a user sets it up: onboarding, a config flow from the REST
API, then the outages the link must survive. Standard library plus aiohttp; run with:

    python tests/e2e/scenario.py MAIN_URL REMOTE_URL REMOTE_HOST_FOR_MAIN

with both containers started and docker on the PATH (the scenario stops and starts them).
"""
from __future__ import annotations

import asyncio
import subprocess
import sys
import time

import aiohttp

CLIENT = "http://localhost/"
PASSWORD = "e2e-password-not-secret"  # throwaway containers, deleted after the run


def log(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def docker(*args: str) -> None:
    log("docker " + " ".join(args))
    subprocess.run(["docker", *args], check=True)


async def wait_until(what: str, check, timeout: float = 300) -> float:
    """Poll check() until it is true; returns the seconds it took."""
    start = time.monotonic()
    while True:
        try:
            if await check():
                took = time.monotonic() - start
                log(f"ok: {what} ({took:.0f} s)")
                return took
        except (aiohttp.ClientError, OSError, asyncio.TimeoutError, KeyError):
            pass
        if time.monotonic() - start > timeout:
            raise AssertionError(f"timed out after {timeout:.0f} s: {what}")
        await asyncio.sleep(2)


class Instance:
    def __init__(self, session: aiohttp.ClientSession, name: str, url: str) -> None:
        self.session, self.name, self.url = session, name, url.rstrip("/")
        self.token = ""

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"}

    async def get(self, path: str):
        async with self.session.get(self.url + path, headers=self._headers()) as resp:
            if resp.status == 404:
                return None
            resp.raise_for_status()
            return await resp.json()

    async def post(self, path: str, data: dict | None = None):
        async with self.session.post(self.url + path, headers=self._headers(), json=data or {}) as resp:
            body = await resp.json(content_type=None)
            if resp.status >= 400:
                raise AssertionError(f"{self.name} {path}: HTTP {resp.status} {body}")
            return body

    async def state(self, entity_id: str) -> str | None:
        state = await self.get(f"/api/states/{entity_id}")
        return state["state"] if state else None

    async def running(self) -> bool:
        return (await self.get("/api/config"))["state"] == "RUNNING"

    async def onboard(self) -> None:
        """Create the owner and log in with it, as the first screen of a new install does."""
        await wait_until(f"{self.name} answers", self._onboarding_open)
        async with self.session.post(self.url + "/api/onboarding/users", json={
            "client_id": CLIENT, "name": "Owner", "username": "owner", "password": PASSWORD, "language": "en",
        }) as resp:
            resp.raise_for_status()
            code = (await resp.json())["auth_code"]
        self.token = await self._token(code)
        self.token = await self.long_lived_token()

    async def _onboarding_open(self) -> bool:
        async with self.session.get(self.url + "/api/onboarding") as resp:
            return resp.status == 200

    async def _token(self, code: str) -> str:
        async with self.session.post(self.url + "/auth/token", data={
            "grant_type": "authorization_code", "code": code, "client_id": CLIENT,
        }) as resp:
            resp.raise_for_status()
            return (await resp.json())["access_token"]

    async def ws(self, command: dict, token: str | None = None):
        """One websocket command, as the logged-in user (or the token given)."""
        async with self.session.ws_connect(self.url.replace("http", "ws", 1) + "/api/websocket") as ws:
            await ws.receive_json()
            await ws.send_json({"type": "auth", "access_token": token or self.token})
            assert (await ws.receive_json())["type"] == "auth_ok"
            await ws.send_json({"id": 1, **command})
            answer = await ws.receive_json()
            assert answer["success"], answer
            return answer["result"]

    async def long_lived_token(self, token: str | None = None) -> str:
        return await self.ws({"type": "auth/long_lived_access_token", "client_name": "e2e", "lifespan": 1}, token)

    async def non_admin_token(self) -> str:
        """A user without administrator rights, logged in once to create its own token."""
        user = await self.ws({"type": "config/auth/create", "name": "Link", "group_ids": ["system-users"],
                              "local_only": False})
        await self.ws({"type": "config/auth_provider/homeassistant/create", "user_id": user["user"]["id"],
                       "username": "link", "password": PASSWORD})
        async with self.session.post(self.url + "/auth/login_flow", json={
            "client_id": CLIENT, "handler": ["homeassistant", None], "redirect_uri": CLIENT,
        }) as resp:
            flow = await resp.json()
        async with self.session.post(self.url + f"/auth/login_flow/{flow['flow_id']}", json={
            "client_id": CLIENT, "username": "link", "password": PASSWORD,
        }) as resp:
            code = (await resp.json())["result"]
        return await self.long_lived_token(await self._token(code))


async def main(main_url: str, remote_url: str, remote_host: str) -> None:
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
        main, remote = Instance(session, "main", main_url), Instance(session, "remote", remote_url)
        await asyncio.gather(main.onboard(), remote.onboard())
        await wait_until("both instances running", lambda: _all(main.running(), remote.running()))
        await remote.post("/api/services/input_boolean/turn_on", {"entity_id": "input_boolean.pump"})

        async def decimals(expected: int) -> None:  # of the remote, then on the main instance (#231)
            await remote.ws({"type": "config/entity_registry/update", "entity_id": "sensor.water",
                             "options_domain": "sensor", "options": {"display_precision": expected}})

        async def shown(expected: int) -> bool:
            entities = (await main.ws({"type": "config/entity_registry/list_for_display"}))["entities"]
            return any(entity["ei"] == "sensor.water" and entity.get("dp") == expected for entity in entities)

        await decimals(1)

        # 1. Set up the link from the UI's flow.
        flow = await main.post("/api/config/config_entries/flow", {"handler": "remote_homeassistant"})
        flow = await main.post(f"/api/config/config_entries/flow/{flow['flow_id']}", {"type": "main"})
        result = await main.post(f"/api/config/config_entries/flow/{flow['flow_id']}", {
            "host": remote_host, "port": 8123, "access_token": remote.token, "max_message_size": 16777216,
            "secure": False, "verify_ssl": False,
        })
        assert result.get("step_id") == "relay", result
        assert "input_boolean.pump" in str(result["data_schema"]), result  # the entities of the remote are offered
        result = await main.post(f"/api/config/config_entries/flow/{flow['flow_id']}", {"include": {}, "exclude": {}})
        assert result["type"] == "create_entry", result
        entry_id = result["result"]["entry_id"]
        await wait_until("remote state relayed", lambda: _is(main.state("input_boolean.pump"), "on"))
        await wait_until("decimals of the remote", lambda: shown(1))
        await decimals(2)
        await wait_until("decimals changed on the remote", lambda: shown(2))

        # 2. An action on the relayed entity runs on the remote.
        await main.post("/api/services/input_boolean/turn_off", {"entity_id": "input_boolean.pump"})
        await wait_until("action forwarded", lambda: _is(remote.state("input_boolean.pump"), "off"))
        await wait_until("new state relayed back", lambda: _is(main.state("input_boolean.pump"), "off"))

        # 3. The remote goes away: the entity stays, unavailable; then everything comes back by itself.
        docker("stop", "-t", "60", "remote")  # time to save its states, or the pump comes back with an old one
        await wait_until("entity kept as unavailable", lambda: _is(main.state("input_boolean.pump"), "unavailable"), 120)
        docker("start", "remote")
        await wait_until("link back after the remote restarted", lambda: _is(main.state("input_boolean.pump"), "off"))

        # 4. The main instance starts while the remote is frozen: it accepts connections and never answers,
        # the worst case for a start that would wait on the link (#383). An address that refuses at once proves less.
        docker("pause", "remote")
        docker("restart", "-t", "60", "main")
        took = await wait_until("main running with the remote frozen", main.running, 280)
        assert took < 120, f"the main instance took {took:.0f} s to start with its remote frozen"
        docker("unpause", "remote")
        await wait_until("link back after both restarted", lambda: _is(main.state("input_boolean.pump"), "off"))

        # 5. A token of a non-admin user, entered with Reconfigure: states and actions still work.
        token = await remote.non_admin_token()
        flow = await main.post("/api/config/config_entries/flow", {"handler": "remote_homeassistant", "entry_id": entry_id})
        result = await main.post(f"/api/config/config_entries/flow/{flow['flow_id']}", {
            "host": remote_host, "port": 8123, "access_token": token, "max_message_size": 16777216,
            "secure": False, "verify_ssl": False,
        })
        assert result.get("reason") == "reconfigure_successful", result

        async def turned_on() -> bool:  # the entry reloads: an action sent before it is back is dropped, by design
            await main.post("/api/services/input_boolean/turn_on", {"entity_id": "input_boolean.pump"})
            await asyncio.sleep(3)
            return await remote.state("input_boolean.pump") == "on"

        await wait_until("action forwarded with a non-admin token", turned_on, 120)
        await wait_until("state relayed with a non-admin token", lambda: _is(main.state("input_boolean.pump"), "on"))

        # 6. Only what has a label of the remote (#409), filtered by the remote itself (#410), still with the
        # non-admin token; the label moves to another entity: applied without a reload.
        label = (await remote.ws({"type": "config/label_registry/create", "name": "Relay"}))["label_id"]
        await remote.ws({"type": "config/entity_registry/update", "entity_id": "input_boolean.pump", "labels": [label]})
        flow = await main.post("/api/config/config_entries/options/flow", {"handler": entry_id})
        flow = await main.post(f"/api/config/config_entries/options/flow/{flow['flow_id']}", {"service_prefix": "remote_"})
        assert flow["step_id"] == "domain_entity_filters", flow
        for answer in ({"include": {"include_labels": [label]}, "exclude": {}}, {}, {}):
            result = await main.post(f"/api/config/config_entries/options/flow/{flow['flow_id']}", answer)
        assert result["type"] == "create_entry", result

        async def reloaded() -> bool:  # one read: the two state reads below can straddle the reload's unload
            data = (await main.get(f"/api/diagnostics/config_entry/{entry_id}"))["data"]
            return data["link"]["state"] == "connected" and data["entities"]["relayed"] == 1

        await wait_until("link back after the options reload", reloaded, 60)
        await wait_until("only the labelled entity relayed", lambda: _all(
            _is(main.state("input_boolean.pump"), "on"), _is(main.state("input_boolean.heater"), None)))
        diagnostics = await main.get(f"/api/diagnostics/config_entry/{entry_id}")
        # From 2024.9 the remote filters; an older one sends every state, filtered on the main instance.
        filters = tuple(int(part) for part in (await remote.get("/api/config"))["version"].split(".")[:2]) >= (2024, 9)
        assert diagnostics["data"]["entities"]["filtered_by_remote"] is filters, diagnostics["data"]["entities"]
        await remote.ws({"type": "config/entity_registry/update", "entity_id": "input_boolean.heater", "labels": [label]})
        await remote.ws({"type": "config/entity_registry/update", "entity_id": "input_boolean.pump", "labels": []})
        await wait_until("the label moved, without a reload", lambda: _all(
            _is(main.state("input_boolean.heater"), "off"), _is(main.state("input_boolean.pump"), None)), 60)

        # 7. By integration (#347), without what is hidden on the remote (#219), applied without a reload as well.
        flow = await main.post("/api/config/config_entries/options/flow", {"handler": entry_id})
        flow = await main.post(f"/api/config/config_entries/options/flow/{flow['flow_id']}", {"service_prefix": "remote_"})
        assert "input_boolean" in str(flow["data_schema"][0]["schema"][1]), flow  # offered under Only, Integrations
        for answer in ({"include": {"include_integrations": ["input_boolean"]}, "exclude": {"exclude_hidden": True}}, {}, {}):
            result = await main.post(f"/api/config/config_entries/options/flow/{flow['flow_id']}", answer)
        assert result["type"] == "create_entry", result
        await wait_until("only the entities of the integration relayed", lambda: _all(
            _is(main.state("input_boolean.pump"), "on"), _is(main.state("input_boolean.heater"), "off"),
            _is(main.state("camera.porch"), "unavailable")), 60)  # a camera left out keeps its line
        await remote.ws({"type": "config/entity_registry/update", "entity_id": "input_boolean.heater", "hidden_by": "user"})
        await wait_until("the hidden entity gone, without a reload", lambda: _all(
            _is(main.state("input_boolean.heater"), None), _is(main.state("input_boolean.pump"), "on")), 60)
        log("all checks passed")


async def _is(value, expected) -> bool:
    return await value == expected


async def _all(*checks) -> bool:
    return all(await asyncio.gather(*checks))


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:4]))
