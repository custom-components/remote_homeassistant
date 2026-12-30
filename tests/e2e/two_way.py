"""Two real Home Assistant instances that relay each other (#294): each has the other's entities, and nothing more.

Run by .github/workflows/e2e.yaml like scenario.py, on two fresh containers:

    python tests/e2e/two_way.py MAIN_URL REMOTE_URL REMOTE_HOST_FOR_MAIN [MAIN_HOST_FOR_REMOTE]

The host names are also the names of the containers. The remote can run an older release of the integration:
it then keeps one useless copy of its own entities, and the growth must still stop there.
"""
from __future__ import annotations

import asyncio
import sys

import aiohttp

from scenario import Instance, _all, _is, docker, log, wait_until


async def link(instance: Instance, host: str, token: str, prefix: str) -> None:
    """Relay another instance under a prefix: asked when adding it, or before 4.9 in the options once it is added."""
    for found in await instance.ws({"type": "config_entries/flow/progress"}):  # they discover each other
        if found["handler"] == "remote_homeassistant":
            async with instance.session.delete(
                f"{instance.url}/api/config/config_entries/flow/{found['flow_id']}", headers=instance._headers()
            ) as resp:
                resp.raise_for_status()
    flow = await instance.post("/api/config/config_entries/flow", {"handler": "remote_homeassistant"})
    choice = "main" if "main" in str(flow["data_schema"]) else "Add a remote node"  # its value before 4.7
    flow = await instance.post(f"/api/config/config_entries/flow/{flow['flow_id']}", {"type": choice})
    result = await instance.post(f"/api/config/config_entries/flow/{flow['flow_id']}", {
        "host": host, "port": 8123, "access_token": token, "max_message_size": 16777216,
        "secure": False, "verify_ssl": False,
    })
    if result.get("step_id") == "relay":
        result = await instance.post(f"/api/config/config_entries/flow/{flow['flow_id']}",
                                     {"entity_prefix": prefix, "include": {}, "exclude": {}})
        assert result["type"] == "create_entry", result
        return
    assert result["type"] == "create_entry", result
    result = await instance.post("/api/config/config_entries/options/flow", {"handler": result["result"]["entry_id"]})
    while result["type"] == "form":
        answer = {"entity_prefix": prefix, "service_prefix": prefix} if result["step_id"] == "init" else {}
        if any(field["name"] == "include" for field in result["data_schema"]):  # sections, from 4.8
            answer = {"include": {}, "exclude": {}}
        result = await instance.post(f"/api/config/config_entries/options/flow/{result['flow_id']}", answer)
    assert result["type"] == "create_entry", result


async def ignore_repairs(instance: Instance) -> None:
    """Repairs are relayed too, each side showing the other's: leave them out, this is about entities."""
    for issue in (await instance.ws({"type": "repairs/list_issues"}))["issues"]:
        await instance.ws({"type": "repairs/ignore_issue", "domain": issue["domain"], "issue_id": issue["issue_id"],
                           "ignore": True})


async def registered(instance: Instance) -> set[str]:
    entries = await instance.ws({"type": "config/entity_registry/list"})
    return {entry["entity_id"] for entry in entries if entry["platform"] == "remote_homeassistant"}


async def main(main_url: str, remote_url: str, remote_host: str, main_host: str = "main") -> None:
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
        main, remote = Instance(session, "main", main_url), Instance(session, "remote", remote_url)
        await asyncio.gather(main.onboard(), remote.onboard())
        await wait_until("both instances running", lambda: _all(main.running(), remote.running()))
        await asyncio.sleep(10)  # some repairs come a moment after the start
        await asyncio.gather(ignore_repairs(main), ignore_repairs(remote))
        await link(main, remote_host, remote.token, "remote_")
        await link(remote, main_host, main.token, "main_")

        async def exchange(value: str) -> None:
            """Each side acts on an entity of the other one, and sees the result."""
            async def acted() -> bool:  # again until the link is up: an action sent before is dropped, by design
                await main.post(f"/api/services/input_boolean/turn_{value}", {"entity_id": "input_boolean.remote_pump"})
                await remote.post(f"/api/services/input_boolean/turn_{value}", {"entity_id": "input_boolean.main_gate"})
                await asyncio.sleep(1)
                return await _all(
                    _is(remote.state("input_boolean.pump"), value), _is(main.state("input_boolean.gate"), value),
                    _is(main.state("input_boolean.remote_pump"), value), _is(remote.state("input_boolean.main_gate"), value),
                )

            await wait_until(f"both sides turned {value} the other's entity", acted, 120)

        async def cameras() -> bool:
            return await _all(
                _is(main.state("camera.remote_porch"), "idle"), _is(remote.state("camera.main_door"), "idle"))

        async def settled() -> tuple[set[str], set[str]]:
            await exchange("off")
            await exchange("on")
            await wait_until("each side has the other's camera", cameras, 60)
            await asyncio.sleep(5)  # time for a copy to come back
            ids = await registered(main), await registered(remote)
            log(f"registered: {len(ids[0])} on main, {len(ids[1])} on remote")
            copies = sorted(entity_id for entity_id in ids[0] | ids[1] if "remote_main_" in entity_id)
            assert not copies, copies
            return ids

        await settled()
        # At its start, an instance shows what it relayed as unavailable, before its own link is up.
        # The reference is taken after the first restart: importing without a prefix, before it is set in the
        # options, an integration before 4.8 removes its own entities of the same ID (sun.sun) until then.
        before = None
        for host in (remote_host, main_host, remote_host):
            docker("restart", "-t", "60", host)
            await wait_until("both instances running", lambda: _all(main.running(), remote.running()))
            after = await settled()
            for name, old, new in zip(("main", "remote"), before or after, after):
                assert new == old, f"{name}: {sorted(new ^ old)}"
            before = after
        log("all checks passed")


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:]))
