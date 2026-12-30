"""An update keeps entity IDs, names and settings, from registries that past releases really wrote.

tests/registries/generate.py made them, and says how to add a release. Each one holds three remotes: workshop without
a prefix (some of its IDs are those of local entities), garage with one, cellar with one in capitals. Those with a
prefix were first imported without it, as the UI does: their first entries are still there, without a state. On each
remote, the user renamed an entity and a camera, named, hid, disabled and placed others.
"""
from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest
from homeassistant.const import EVENT_HOMEASSISTANT_START
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import category_registry as cr
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import floor_registry as fr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers import label_registry as lr
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

try:  # pytest-homeassistant (Home Assistant 2026.11 and later)
    from pytest_homeassistant.common import async_fire_time_changed
except ImportError:  # pytest-homeassistant-custom-component (older Home Assistant)
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.remote_homeassistant.const import DOMAIN

from .conftest import TOKEN, FakeRemote, MockConfigEntry, _heartbeat_timers_done, state_of, wait_for

RELEASES = sorted(path.stem for path in (Path(__file__).parent / "registries").glob("*.json"))
ENTITY_FIELDS = ("id", "entity_id", "unique_id", "platform", "name", "icon", "area_id", "labels", "aliases",
                 "disabled_by", "hidden_by", "options")
# 4.6 went on writing the state of a renamed camera under its first ID, the one in use: since 4.7 the registry follows.
CAMERAS_MOVED_BACK = {
    "4.6.1": {"camera.my_workshop_porch": "camera.porch", "camera.my_garage_porch": "camera.garage_porch"},
}
# Known bug, since 4.7: with capitals in the prefix, that does not work, and the state moves to the new ID.
STATES_LOST = {"4.6.1": {"camera.cellar_porch"}}
DEVICE_FIELDS = ("id", "identifiers", "name_by_user", "area_id", "labels", "disabled_by")


@pytest.fixture
def load_registries():
    """Home Assistant's test fixture does not load empty ones: `upgraded` loads those of the release."""
    return False


@pytest.fixture(params=RELEASES)
def saved(request):
    path = Path(__file__).parent / "registries" / f"{request.param}.json"
    return {"release": request.param, **json.loads(path.read_text(encoding="utf-8"))}


@pytest.fixture
async def upgraded(hass, hass_storage, socket_enabled, saved):
    """This version, started on the storage of that release. Yields the registry entries as they were loaded."""
    hass_storage.update(saved["storage"])
    if hasattr(dr, "async_setup"):  # recent Home Assistant
        dr.async_setup(hass)
    for registry in (ar, cr, dr, er, fr, ir, lr):
        await registry.async_load(hass)
    before = {"entities": _entities(hass), "devices": _devices(hass, saved)}
    for entity_id in saved["local"]:
        hass.states.async_set(entity_id, "local")
    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)  # the entries of the registry are written as unavailable
    await hass.async_block_till_done()

    remotes, entries = [], []
    try:
        for stored in saved["storage"]["core.config_entries"]["data"]["entries"]:
            remote = FakeRemote()
            remote.uuid, remote.states = stored["unique_id"], saved["remotes"][stored["unique_id"]]
            await remote.server.start_server()
            remotes.append(remote)
            entries.append(MockConfigEntry(
                domain=DOMAIN, options=stored["options"], version=stored["version"], minor_version=stored["minor_version"],
                data={**stored["data"], "host": "127.0.0.1", "port": remote.server.port, "access_token": TOKEN},
                **{key: stored[key] for key in ("entry_id", "unique_id", "title", "source")},
            ))
            entries[-1].add_to_hass(hass)
        assert await async_setup_component(hass, DOMAIN, {})  # sets every entry up, as at a start
        # The cameras can come after the rest
        await wait_for(lambda: all(
            state_of(hass, f"group.{_prefix(entry)}room".lower()) == "off"
            and state_of(hass, f"camera.{_prefix(entry)}yard".lower()) == "idle"
            for entry in entries
        ))
        for minutes in (1, 2):  # Home Assistant cleans the devices after 10 s, then ends the timer that spaces the cleanups
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=minutes))
            await hass.async_block_till_done()
        yield before
    finally:
        for entry in entries:
            await hass.config_entries.async_unload(entry.entry_id)
        for remote in remotes:
            remote.available = False
            await remote.drop()
            await remote.server.close()
        await _heartbeat_timers_done()


def _prefix(entry) -> str:
    return entry.options.get("entity_prefix", "")


def _entities(hass) -> dict[str, dict]:
    return {
        entity_id: {field: getattr(entry, field) for field in ENTITY_FIELDS}
        for entity_id, entry in er.async_get(hass).entities.items()
    }


def _devices(hass, saved) -> list[dict]:
    registry = dr.async_get(hass)
    return [
        {field: getattr(device, field) for field in DEVICE_FIELDS}
        for entry in saved["storage"]["core.config_entries"]["data"]["entries"]
        for device in dr.async_entries_for_config_entry(registry, entry["entry_id"])
    ]


async def test_registries_are_kept(hass, saved, upgraded):
    stored = saved["storage"]
    # What the release wrote is what was loaded: the comparison below is about the real thing
    assert set(upgraded["entities"]) == {e["entity_id"] for e in stored["core.entity_registry"]["data"]["entities"]}
    for host in ("workshop", "garage", "cellar"):
        assert f"input_boolean.my_{host}_lamp" in upgraded["entities"]
        assert upgraded["entities"][f"camera.my_{host}_porch"]["name"] == "My porch"

    after = _entities(hass)
    moved = CAMERAS_MOVED_BACK.get(saved["release"], {})
    expected = {entity_id: entry for entity_id, entry in upgraded["entities"].items() if entity_id not in moved.values()}
    for entity_id, first_id in moved.items():  # the leftover that had taken the first ID is dropped
        expected[first_id] = {**expected.pop(entity_id), "entity_id": first_id}
    assert {entity_id: after.get(entity_id) for entity_id in expected} == expected
    # Only the sensors a newer version adds
    uuids = saved["remotes"]
    assert {e["unique_id"] for e in after.values()} - {e["unique_id"] for e in upgraded["entities"].values()} <= {
        f"{uuid}_data_received" for uuid in uuids}

    assert [device["name_by_user"] for device in upgraded["devices"]] == ["My workshop", "My garage", "My cellar"]
    assert _devices(hass, saved) == upgraded["devices"]


async def test_entities_stay_under_their_remote(hass, saved, upgraded):
    """An entry attached to a remote stays attached to that one."""
    registry = er.async_get(hass)
    for entry in saved["storage"]["core.entity_registry"]["data"]["entities"]:
        if entry["config_entry_id"]:
            assert registry.async_get(entry["entity_id"]).config_entry_id == entry["config_entry_id"], entry["entity_id"]


async def test_states_stay_under_their_ids(hass, saved, upgraded):
    """What automations and dashboards use still has a state, whatever the registry says."""
    lost = {
        entity_id for entity_id in saved["live"]
        if (state := hass.states.get(entity_id)) is None or state.attributes.get("restored")
    }
    assert lost == STATES_LOST.get(saved["release"], set())
    for entity_id in saved["local"]:
        assert state_of(hass, entity_id) == "local"


async def test_settings_are_kept(hass, saved, upgraded):
    for stored in saved["storage"]["core.config_entries"]["data"]["entries"]:
        entry = hass.config_entries.async_get_entry(stored["entry_id"])
        assert dict(entry.options) == stored["options"]
        assert (entry.title, entry.unique_id) == (stored["title"], stored["unique_id"])
        assert {**entry.data, "host": None, "port": None, "access_token": None} == {
            **stored["data"], "host": None, "port": None, "access_token": None}
