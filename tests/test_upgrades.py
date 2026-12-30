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
# Renamed by the user before 4.9 (4.7 for the cameras), which had no effect: the entry gets the ID in use again.
RENAMES_LEFT_OUT = {
    "4.6.1": {"camera.my_garage_porch": "camera.garage_porch", "camera.my_cellar_porch": "camera.cellar_porch",
              "input_boolean.my_garage_lamp": "input_boolean.garage_lamp",
              "input_boolean.my_cellar_lamp": "input_boolean.cellar_lamp"},
    "4.7.1": {"input_boolean.my_garage_lamp": "input_boolean.garage_lamp",
              "input_boolean.my_cellar_lamp": "input_boolean.cellar_lamp"},
    "4.8": {"input_boolean.my_workshop_lamp": "input_boolean.lamp",
            "input_boolean.my_garage_lamp": "input_boolean.garage_lamp",
            "input_boolean.my_cellar_lamp": "input_boolean.cellar_lamp"},
}
# The entry with the ID in use was the one of a leftover: they exchanged their unique IDs.
UNIQUE_IDS_SWAPPED = {
    "4.6.1": [("camera.porch", "camera.my_workshop_porch"), ("input_boolean.lamp", "input_boolean.my_workshop_lamp"),
              ("zone.home", "zone.home_2")],
    "4.7.1": [("input_boolean.lamp", "input_boolean.my_workshop_lamp"), ("zone.home", "zone.home_2")],
}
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
        entity_id: {field: getattr(entry, field) for field in ENTITY_FIELDS} | {
            "options": {domain: options for domain, options in entry.options.items() if domain != DOMAIN}}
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
    expected = dict(upgraded["entities"])
    for entity_id, first_id in RENAMES_LEFT_OUT.get(saved["release"], {}).items():
        assert first_id not in expected
        expected[first_id] = {**expected.pop(entity_id), "entity_id": first_id}
    for one, two in UNIQUE_IDS_SWAPPED.get(saved["release"], []):
        unique_ids = expected[one]["unique_id"], expected[two]["unique_id"]
        expected[two], expected[one] = ({**expected[entity_id], "unique_id": unique_id}
                                        for entity_id, unique_id in zip((two, one), unique_ids))
    assert {entity_id: after.get(entity_id) for entity_id in expected} == expected
    # Only the sensors a newer version adds
    uuids = saved["remotes"]
    assert {e["unique_id"] for e in after.values()} - {e["unique_id"] for e in upgraded["entities"].values()} <= {
        f"{uuid}_{sensor}" for uuid in uuids for sensor in ("data_received", "connectivity")}

    assert [device["name_by_user"] for device in upgraded["devices"]] == ["My workshop", "My garage", "My cellar"]
    assert _devices(hass, saved) == upgraded["devices"]


async def test_entities_stay_under_their_remote(hass, saved, upgraded):
    """An entry attached to a remote stays attached to that one, and what is relayed is under its remote (#290)."""
    registry = er.async_get(hass)
    for entry in saved["storage"]["core.entity_registry"]["data"]["entities"]:
        if entry["config_entry_id"] and entry["entity_id"] not in RENAMES_LEFT_OUT.get(saved["release"], {}):
            assert registry.async_get(entry["entity_id"]).config_entry_id == entry["config_entry_id"], entry["entity_id"]
    remotes = {entry.unique_id[:16]: entry.entry_id for entry in hass.config_entries.async_entries(DOMAIN)}
    for entity_id in saved["live"]:
        entry = registry.async_get(entity_id)
        assert entry.config_entry_id == remotes[entry.unique_id[:16]], entity_id


async def test_states_stay_under_their_ids(hass, saved, upgraded):
    """What automations and dashboards use still has a state, whatever the registry says."""
    lost = {
        entity_id for entity_id in saved["live"]
        if (state := hass.states.get(entity_id)) is None or state.attributes.get("restored")
    }
    assert not lost
    for entity_id in saved["local"]:
        assert state_of(hass, entity_id) == "local"


async def test_settings_are_kept(hass, saved, upgraded):
    for stored in saved["storage"]["core.config_entries"]["data"]["entries"]:
        entry = hass.config_entries.async_get_entry(stored["entry_id"])
        assert dict(entry.options) == stored["options"]
        assert (entry.title, entry.unique_id) == (stored["title"], stored["unique_id"])
        data = {key: value for key, value in entry.data.items() if key != "noted_prefix"}  # until the next start
        assert {**data, "host": None, "port": None, "access_token": None} == {
            **stored["data"], "host": None, "port": None, "access_token": None}
