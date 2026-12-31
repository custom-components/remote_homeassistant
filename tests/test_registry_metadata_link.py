"""Exercise optional metadata through a real websocket, including failure paths."""
import json

import pytest
from homeassistant.helpers import device_registry as dr, entity_registry as er

from custom_components.remote_homeassistant import async_remove_config_entry_device
from custom_components.remote_homeassistant.diagnostics import async_get_config_entry_diagnostics
from .conftest import REMOTE_UUID, connection_state, setup_entry, state_of, wait_for


def configure(hass, remote, entry, selected=None):
    remote.states["number.timer"] = {"state": "0", "attributes": {"friendly_name": "Timer"}}
    remote.registry_entities = [{"ei": "number.timer", "di": "plug", "ec": 0}]
    remote.registry_details = [{"entity_id": "number.timer", "device_id": "plug", "entity_category": "config"}]
    remote.entity_categories = {"0": "config", "1": "diagnostic"}
    remote.devices = [{"id": "plug", "name": "Test plug"}]
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options={
        **entry.options, "registry_metadata_entities": selected or ["number.timer"]})


def registered(hass, entity_id="number.garage_timer"):
    return er.async_get(hass).async_get(entity_id)


async def imported(hass):
    await wait_for(lambda: registered(hass) is not None and registered(hass).device_id is not None)


async def test_metadata_on_import_update_and_reload(hass, remote, config_entry):
    configure(hass, remote, config_entry)
    registry = er.async_get(hass)
    before = registry.async_get_or_create("number", "remote_homeassistant",
        f"{REMOTE_UUID[:16]}_number.garage_timer", suggested_object_id="garage_timer")
    await setup_entry(hass, config_entry)
    await imported(hass)
    after = registered(hass)
    assert (after.id, after.unique_id) == (before.id, before.unique_id)
    assert after.entity_category == "config"
    assert hass.states.get(after.entity_id).attributes["friendly_name"] == "Timer"
    await remote.set_state("number.timer", "1", friendly_name="Updated timer")
    await wait_for(lambda: state_of(hass, after.entity_id) == "1")
    assert hass.states.get(after.entity_id).attributes["friendly_name"] == "Updated timer"
    await hass.config_entries.async_reload(config_entry.entry_id)
    await wait_for(lambda: connection_state(hass) == "connected" and state_of(hass, after.entity_id) == "1")
    assert registered(hass).device_id == after.device_id
    assert registered(hass).id == before.id
    assert remote.service_calls == []


async def test_opt_out_has_no_extra_registry_queries(hass, remote, config_entry):
    remote.states["number.timer"] = {"state": "0", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "number.garage_timer") == "0")
    assert remote.received["config/entity_registry/list"] == 0
    assert remote.received["config/entity_registry/list_for_display"] == 0
    assert remote.received["config/device_registry/list"] == 0
    await wait_for(lambda: connection_state(hass) == "connected")
    assert config_entry.runtime_data._metadata_task is None


@pytest.mark.parametrize("failure", ["refused", "silent"])
async def test_optional_metadata_never_blocks_states(hass, remote, config_entry, failure):
    configure(hass, remote, config_entry)
    commands = {"config/entity_registry/list_for_display", "config/device_registry/list"}
    if failure == "refused":
        remote.unknown_commands.update(commands)
    else:
        remote.silent_commands.update(commands)
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "number.garage_timer") == "0" and connection_state(hass) == "connected")
    await remote.set_state("number.timer", "2")
    await wait_for(lambda: state_of(hass, "number.garage_timer") == "2")
    assert remote.connection_count == 1
    assert remote.service_calls == []
    if failure == "silent":
        await wait_for(lambda: all(remote.received[c] for c in commands))
        await hass.config_entries.async_unload(config_entry.entry_id)


async def test_deselection_undoes_metadata_after_reload(hass, remote, config_entry):
    configure(hass, remote, config_entry)
    await setup_entry(hass, config_entry)
    await imported(hass)
    before = registered(hass)
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, "registry_metadata_entities": []})
    await hass.config_entries.async_reload(config_entry.entry_id)
    await wait_for(lambda: state_of(hass, before.entity_id) == "0" and registered(hass).device_id is None)
    after = registered(hass)
    assert (after.id, after.unique_id, after.config_entry_id) == (before.id, before.unique_id, config_entry.entry_id)
    assert after.entity_category is None


async def test_reconnect_refreshes_device_and_refusal_retains_link(hass, remote, config_entry):
    configure(hass, remote, config_entry)
    await setup_entry(hass, config_entry)
    await imported(hass)
    device_id = registered(hass).device_id
    remote.devices[0].update(model="Revised", sw_version="2")
    await remote.drop()
    await wait_for(lambda: dr.async_get(hass).async_get(device_id).model == "Revised")
    assert registered(hass).device_id == device_id
    reads = remote.received["config/device_registry/list"]
    previous = config_entry.runtime_data._metadata_task
    remote.unknown_commands.add("config/device_registry/list")
    await remote.drop()
    await wait_for(lambda: remote.received["config/device_registry/list"] > reads)
    await wait_for(lambda: config_entry.runtime_data._metadata_task is not previous)
    await config_entry.runtime_data._metadata_task
    assert registered(hass).device_id == device_id
    assert state_of(hass, "number.garage_timer") == "0"


async def test_new_entity_and_registry_updates_without_reconnect(hass, remote, config_entry):
    configure(hass, remote, config_entry, ["number.timer", "sensor.new"])
    await setup_entry(hass, config_entry)
    await imported(hass)
    remote.registry_entities.append({"ei": "sensor.new", "di": "plug", "ec": 1})
    await remote.push_event({"action": "create", "entity_id": "sensor.new"}, "entity_registry_updated")
    await remote.set_state("sensor.new", "3")
    await wait_for(lambda: registered(hass, "sensor.garage_new") is not None
        and registered(hass, "sensor.garage_new").device_id is not None)
    assert registered(hass, "sensor.garage_new").entity_category == "diagnostic"
    remote.devices[0]["model"] = "Updated while connected"
    await remote.push_event({"action": "update", "device_id": "plug"}, "device_registry_updated")
    await wait_for(lambda: dr.async_get(hass).async_get(registered(hass).device_id).model == "Updated while connected")
    assert remote.connection_count == 1
    assert remote.service_calls == []


async def test_only_a_copied_device_gone_from_the_remote_can_be_deleted(hass, remote, config_entry):
    configure(hass, remote, config_entry)
    await setup_entry(hass, config_entry)
    await imported(hass)
    devices, entities = dr.async_get(hass), er.async_get(hass)
    copied = devices.async_get(registered(hass).device_id)
    own = devices.async_get(entities.async_get("sensor.garage_connection").device_id)
    assert config_entry.supports_remove_device
    assert not await async_remove_config_entry_device(hass, config_entry, own)
    assert not await async_remove_config_entry_device(hass, config_entry, copied)

    # The device leaves the remote with its entity: the entry here keeps its settings until deleted by hand.
    remote.devices, remote.registry_entities = [], []
    await remote.remove_state("number.timer")
    await remote.push_event({"action": "remove", "entity_id": "number.timer"}, "entity_registry_updated")
    await wait_for(lambda: config_entry.runtime_data.registry_metadata.devices == {})
    assert registered(hass).device_id == copied.id
    assert await async_remove_config_entry_device(hass, config_entry, copied)
    assert not await async_remove_config_entry_device(hass, config_entry, own)


async def test_an_entity_deleted_here_has_its_device_again_when_it_comes_back(hass, remote, config_entry):
    """Home Assistant restores what the integration had noted on it, without its device and its category."""
    configure(hass, remote, config_entry)
    await setup_entry(hass, config_entry)
    await imported(hass)
    rows = remote.registry_entities, remote.devices
    remote.devices, remote.registry_entities = [], []
    await remote.remove_state("number.timer")
    await remote.push_event({"action": "remove", "entity_id": "number.timer"}, "entity_registry_updated")
    await wait_for(lambda: config_entry.runtime_data.registry_metadata.devices == {})
    dr.async_get(hass).async_remove_device(registered(hass).device_id)
    await wait_for(lambda: registered(hass) is None)

    remote.registry_entities, remote.devices = rows
    await remote.push_event({"action": "create", "entity_id": "number.timer"}, "entity_registry_updated")
    await remote.set_state("number.timer", "1")
    await imported(hass)
    assert registered(hass).entity_category == "config"


async def test_changes_in_a_burst_are_read_once(hass, remote, config_entry):
    configure(hass, remote, config_entry)
    await setup_entry(hass, config_entry)
    await imported(hass)
    await wait_for(lambda: config_entry.runtime_data._metadata_task.done())
    before = remote.received["config/device_registry/list"]
    for _ in range(3):
        await remote.push_event({"action": "update", "device_id": "plug"}, "device_registry_updated")
    await wait_for(lambda: remote.received["config/device_registry/list"] > before)
    await wait_for(lambda: config_entry.runtime_data._metadata_task.done())
    assert remote.received["config/device_registry/list"] == before + 1


async def test_a_copied_device_left_empty_can_be_deleted(hass, remote, config_entry):
    configure(hass, remote, config_entry)
    await setup_entry(hass, config_entry)
    await imported(hass)
    copied = dr.async_get(hass).async_get(registered(hass).device_id)
    hass.config_entries.async_update_entry(config_entry, options={
        **config_entry.options, "registry_metadata_entities": []})
    await wait_for(lambda: registered(hass).device_id is None)
    await hass.async_block_till_done()
    assert await async_remove_config_entry_device(hass, config_entry, copied)


async def test_selected_camera_keeps_camera_platform_behavior(hass, remote, config_entry):
    configure(hass, remote, config_entry, ["camera.front"])
    remote.states["camera.front"] = {"state": "idle", "attributes": {"friendly_name": "Front"}}
    remote.registry_entities.append({"ei": "camera.front", "di": "plug", "ec": 0})
    remote.registry_details.append({"entity_id": "camera.front", "device_id": "plug", "entity_category": "config"})
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "camera.garage_front") == "idle")
    if hasattr(config_entry.runtime_data, "_metadata_task"):
        await wait_for(lambda: config_entry.runtime_data._metadata_task is not None
            and config_entry.runtime_data._metadata_task.done())
    camera = registered(hass, "camera.garage_front")
    assert camera.entity_category is None
    # Camera's own device remains the connection device, never the mirrored plug.
    device = dr.async_get(hass).async_get(camera.device_id)
    assert device is None or ("remote_homeassistant", f"{REMOTE_UUID}:device:plug") not in device.identifiers
    assert not any(("remote_homeassistant", f"{REMOTE_UUID}:device:plug") in d.identifiers
        for d in dr.async_entries_for_config_entry(dr.async_get(hass), config_entry.entry_id))


async def test_legacy_name_options_are_redacted_not_applied(hass, remote, config_entry):
    configure(hass, remote, config_entry)
    hass.config_entries.async_update_entry(config_entry,
        data={**config_entry.data, "registry_metadata_names": {"number.timer": "Private family name"}},
        options={**config_entry.options, "registry_metadata_names": {"number.timer": "Private family name"}})
    await setup_entry(hass, config_entry)
    await imported(hass)
    diagnostic = await async_get_config_entry_diagnostics(hass, config_entry)
    assert "Private family name" not in json.dumps(diagnostic)
    assert hass.states.get("number.garage_timer").attributes["friendly_name"] == "Timer"


async def test_metadata_timeout_does_not_disconnect_and_can_recover(hass, remote, config_entry, monkeypatch):
    from custom_components.remote_homeassistant import connection
    monkeypatch.setattr(connection, "METADATA_TIMEOUT", 0.05)
    configure(hass, remote, config_entry)
    remote.silent_commands.update({"config/entity_registry/list_for_display", "config/device_registry/list"})
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "number.garage_timer") == "0")
    await wait_for(lambda: config_entry.runtime_data._metadata_task is not None
        and config_entry.runtime_data._metadata_task.done())
    assert connection_state(hass) == "connected"
    await remote.set_state("number.timer", "4")
    await wait_for(lambda: state_of(hass, "number.garage_timer") == "4")
    remote.silent_commands.clear()
    previous = config_entry.runtime_data._metadata_task
    await remote.push_event({"action": "update", "device_id": "plug"}, "device_registry_updated")
    await wait_for(lambda: config_entry.runtime_data._metadata_task is not previous)
    await config_entry.runtime_data._metadata_task
    await imported(hass)
    assert remote.connection_count == 1


async def test_local_metadata_error_does_not_discard_states(hass, remote, config_entry, monkeypatch):
    configure(hass, remote, config_entry)
    await setup_entry(hass, config_entry)
    await imported(hass)

    calls = 0

    def broken(*args):
        nonlocal calls
        calls += 1
        raise ValueError("registry update failed")

    monkeypatch.setattr(config_entry.runtime_data.registry_metadata, "apply", broken)
    await remote.set_state("number.timer", "5")
    await wait_for(lambda: state_of(hass, "number.garage_timer") == "5")
    previous = config_entry.runtime_data._metadata_task
    await previous
    before_refresh = calls
    await remote.push_event({"action": "update", "device_id": "plug"}, "device_registry_updated")
    await wait_for(lambda: config_entry.runtime_data._metadata_task is not previous)
    await config_entry.runtime_data._metadata_task
    assert calls > before_refresh
    assert remote.connection_count == 1
    assert connection_state(hass) == "connected"


async def test_metadata_respects_filters_and_local_ownership(hass, remote, config_entry):
    configure(hass, remote, config_entry, ["number.timer", "switch.pump", "sensor.local"])
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    remote.states["sensor.local"] = {"state": "remote", "attributes": {}}
    remote.registry_entities += [
        {"ei": "switch.pump", "di": "plug", "ec": 0},
        {"ei": "sensor.local", "di": "plug", "ec": 0},
    ]
    registry = er.async_get(hass)
    owned = registry.async_get_or_create("sensor", "other_integration", "local", suggested_object_id="garage_local")
    hass.states.async_set(owned.entity_id, "local")
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, "exclude_entities": ["switch.pump"]})
    await setup_entry(hass, config_entry)
    await imported(hass)
    assert registered(hass, "switch.garage_pump") is None
    assert registry.async_get(owned.entity_id).device_id is None
    assert state_of(hass, owned.entity_id) == "local"


async def test_metadata_with_label_filters(hass, remote, config_entry):
    configure(hass, remote, config_entry)
    remote.devices[0]["labels"] = ["chosen"]
    remote.labels = {"chosen": "Chosen"}
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, "include_labels": ["chosen"]})
    await setup_entry(hass, config_entry)
    await imported(hass)
    remote.devices[0]["model"] = "Filtered update"
    await remote.push_event({"action": "update", "device_id": "plug"}, "device_registry_updated")
    await wait_for(lambda: dr.async_get(hass).async_get(registered(hass).device_id).model == "Filtered update")
    assert remote.connection_count == 1


async def test_removing_connection_removes_selected_registry_entries(hass, remote, config_entry):
    configure(hass, remote, config_entry)
    await setup_entry(hass, config_entry)
    await imported(hass)
    await hass.config_entries.async_remove(config_entry.entry_id)
    await hass.async_block_till_done()
    assert registered(hass) is None
    assert hass.states.get("number.garage_timer") is None
