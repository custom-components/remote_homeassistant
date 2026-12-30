"""Registries as past releases really leave them, for tests/test_upgrades.py.

Runs each release in a container, linked to three real remotes (no prefix, a prefix, a prefix with capitals), makes the
changes a user makes in the UI, restarts it, and saves its registries as tests/registries/<release>.json. Nothing comes
from a real installation: the containers are created for this and removed at the end, tokens and addresses are left out.

To add a release, or to regenerate them all (needs Docker and aiohttp, takes a minute or two):

    python tests/registries/generate.py 4.6.1 4.7.1 4.8

IDs differ at each run: the tests read them from the file. Home Assistant is the oldest supported one, so that both
versions of the CI can load the result.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import aiohttp

FOLDER = Path(__file__).parent
sys.path.insert(0, str(FOLDER.parent / "e2e"))
from scenario import Instance, _all, wait_until  # noqa: E402

IMAGE = "ghcr.io/home-assistant/home-assistant:2024.12.5"
NETWORK = "registries"
LABEL = "remote_homeassistant.registries"  # on what this script creates: it removes nothing else
REMOTES = {"workshop": "", "garage": "garage_", "cellar": "Cellar_"}  # host name -> prefix on the main instance
SECRETS = ("access_token", "entity_picture", "user_id")  # state attributes; the picture of a camera holds a token

COMMON = """
homeassistant:
  name: {name}
  latitude: 0
  longitude: 0
  elevation: 0
  unit_system: metric
  time_zone: UTC
"""
MAIN = COMMON + """
input_boolean:
  pump:  # the ID the remote without a prefix also has
    name: Local pump
"""
REMOTE = COMMON + """
remote_homeassistant:
  instances:
input_boolean:
  pump:
    name: Pump
  lamp:
    name: Lamp
  heater:
    name: Heater
  fan:
    name: Fan
template:
  - sensor:
      - name: Temperature
        unique_id: temperature
        state: "21.456"
        unit_of_measurement: "°C"
        device_class: temperature
group:
  room:
    name: Room
    entities: [input_boolean.lamp, input_boolean.fan]
camera:
  - platform: ffmpeg  # never opened: only its state is relayed
    name: Porch
    input: /dev/null
  - platform: ffmpeg
    name: Yard
    input: /dev/null
"""


def run(*command: str) -> str:
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()


def start(name: str, release: str, configuration: str) -> str:
    """A container named after the instance, with that release of the integration. Returns its URL."""
    with tempfile.TemporaryDirectory() as folder:
        archive = subprocess.run(["git", "archive", release, "custom_components"], check=True, capture_output=True,
                                 cwd=FOLDER.parents[1])
        subprocess.run(["tar", "-x", "-C", folder], check=True, input=archive.stdout)
        (Path(folder) / "configuration.yaml").write_text(configuration, encoding="utf-8")
        run("docker", "create", "--label", LABEL, "--name", name, "--network", NETWORK, "-p", "127.0.0.1::8123", IMAGE)
        run("docker", "cp", f"{folder}/.", f"{name}:/config")
    run("docker", "start", name)
    return url(name)


def url(name: str) -> str:
    return "http://" + run("docker", "port", name, "8123/tcp").splitlines()[0]  # another port after a restart


async def states(instance: Instance) -> dict[str, dict]:
    return {
        state["entity_id"]: {
            "state": state["state"],
            "attributes": {key: value for key, value in state["attributes"].items() if key not in SECRETS},
        }
        for state in await instance.get("/api/states")
    }


async def live(instance: Instance) -> tuple[list[str], list[str]]:
    """Entity IDs that have a state, which automations and dashboards can use: the instance's own, the relayed ones."""
    entries = await instance.ws({"type": "config/entity_registry/list"})
    platforms = {entry["entity_id"]: entry["platform"] for entry in entries}
    own, relayed = [], []
    for entity_id, state in sorted((await states(instance)).items()):
        if state["attributes"].get("restored"):
            continue
        # Without a registry entry: relayed states have this attribute. Before 4.8, a remote without a prefix writes
        # over a local entity of the same ID, which has it too then.
        platform = platforms.get(entity_id) or ("unique_id" in state["attributes"] and "remote_homeassistant")
        (relayed if platform == "remote_homeassistant" else own).append(entity_id)
    return own, relayed


async def link(main: Instance, host: str, uuid: str, token: str, prefix: str) -> None:
    """Add the remote, which imports everything at once, then set the prefix in the options: the only way in the UI."""
    flow = await main.post("/api/config/config_entries/flow", {"handler": "remote_homeassistant"})
    choice = "main" if "main" in str(flow["data_schema"]) else "Add a remote node"  # its value before 4.7
    flow = await main.post(f"/api/config/config_entries/flow/{flow['flow_id']}", {"type": choice})
    result = await main.post(f"/api/config/config_entries/flow/{flow['flow_id']}", {
        "host": host, "port": 8123, "access_token": token, "max_message_size": 16777216,
        "secure": False, "verify_ssl": False,
    })
    assert result["type"] == "create_entry", result

    async def imported(prefix: str) -> bool:
        entries = await main.ws({"type": "config/entity_registry/list"})
        return f"{uuid[:16]}_group.{prefix}room" in {entry["unique_id"] for entry in entries}

    await wait_until(f"{main.name}: {host} imported", lambda: imported(""), 60)
    if not prefix:
        return
    form = await main.post("/api/config/config_entries/options/flow", {"handler": result["result"]["entry_id"]})
    while form["type"] == "form":
        answer = {"entity_prefix": prefix, "service_prefix": f"{host}_"} if form["step_id"] == "init" else {}
        if any(field["name"] == "include" for field in form["data_schema"]):  # sections, from 4.8
            answer = {"include": {}, "exclude": {}}
        form = await main.post(f"/api/config/config_entries/options/flow/{form['flow_id']}", answer)
    assert form["type"] == "create_entry", form
    await wait_until(f"{main.name}: {host} under its prefix", lambda: imported(prefix), 60)


async def personalize(main: Instance, host: str, uuid: str, prefix: str) -> None:
    """What a user changes in the UI, on the registry entries of one remote."""
    ids = {entry["unique_id"]: entry["entity_id"] for entry in await main.ws({"type": "config/entity_registry/list"})}
    area = (await main.ws({"type": "config/area_registry/create", "name": f"{host} area"}))["area_id"]
    label = (await main.ws({"type": "config/label_registry/create", "name": f"{host} label"}))["label_id"]
    for source, changes in {
        "input_boolean.lamp": {"new_entity_id": f"input_boolean.my_{host}_lamp"},
        "input_boolean.heater": {"name": "Big heater", "icon": "mdi:fire", "area_id": area, "labels": [label],
                                 "aliases": ["warmth"]},
        "input_boolean.fan": {"disabled_by": "user"},
        "sensor.temperature": {"hidden_by": "user", "options_domain": "sensor", "options": {"display_precision": 1}},
        "camera.porch": {"new_entity_id": f"camera.my_{host}_porch", "name": "My porch"},
    }.items():
        domain, object_id = source.split(".")
        await main.ws({"type": "config/entity_registry/update",
                       "entity_id": ids[f"{uuid[:16]}_{domain}.{prefix}{object_id}"], **changes})
    devices = await main.ws({"type": "config/device_registry/list"})
    device = next(device for device in devices if ["remote_homeassistant", f"remote_{uuid}"] in device["identifiers"])
    await main.ws({"type": "config/device_registry/update", "device_id": device["id"], "name_by_user": f"My {host}",
                   "area_id": area})


async def generate(session: aiohttp.ClientSession, release: str, remotes: dict[str, Instance]) -> None:
    name = f"registries-{release}"
    main = Instance(session, name, start(name, release, MAIN.format(name="Main")))
    await main.onboard()
    await wait_until(f"{name} running", main.running)
    await main.get("/api/services")  # as an open UI does: before 4.8, the integration does not unload without it
    uuids = {host: (await remote.get("/api/remote_homeassistant/discovery"))["uuid"] for host, remote in remotes.items()}
    for host, prefix in REMOTES.items():
        await link(main, host, uuids[host], remotes[host].token, prefix)
        await personalize(main, host, uuids[host], prefix)

    run("docker", "restart", "-t", "60", name)
    main.url = url(name)
    await wait_until(f"{name} running again", main.running)

    async def relayed() -> bool:
        return {f"group.{prefix.lower()}room" for prefix in REMOTES.values()} <= set((await live(main))[1])

    await wait_until(f"{name}: every remote is back", relayed, 60)
    await asyncio.sleep(3)
    own, relayed_ids = await live(main)
    result = {
        "local": own,
        "live": relayed_ids,
        "remotes": {uuids[host]: await states(remote) for host, remote in remotes.items()},
        "storage": {},
    }
    run("docker", "stop", "-t", "60", name)  # writes the storage
    with tempfile.TemporaryDirectory() as folder:
        run("docker", "cp", f"{name}:/config/.storage", folder)
        for key in ("area_registry", "label_registry", "device_registry", "entity_registry", "config_entries"):
            path = Path(folder) / ".storage" / f"core.{key}"
            result["storage"][f"core.{key}"] = json.loads(path.read_text(encoding="utf-8"))
    entries = result["storage"]["core.config_entries"]["data"]
    entries["entries"] = [entry for entry in entries["entries"] if entry["domain"] == "remote_homeassistant"]
    for entry in entries["entries"]:
        entry["data"]["access_token"] = "removed"
    (FOLDER / f"{release}.json").write_text(json.dumps(result, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def clean() -> None:
    if containers := run("docker", "ps", "-aq", "--filter", f"label={LABEL}").split():
        run("docker", "rm", "-f", *containers)
    if networks := run("docker", "network", "ls", "-q", "--filter", f"label={LABEL}").split():
        run("docker", "network", "rm", *networks)


async def main(releases: list[str]) -> None:
    clean()  # what an interrupted run left
    run("docker", "network", "create", "--label", LABEL, NETWORK)
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
            remotes = {host: Instance(session, host, start(host, releases[-1], REMOTE.format(name=host.title())))
                       for host in REMOTES}
            await asyncio.gather(*(remote.onboard() for remote in remotes.values()))
            await wait_until("remotes running", lambda: _all(*(remote.running() for remote in remotes.values())))
            await asyncio.gather(*(generate(session, release, remotes) for release in releases))
    finally:
        clean()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
