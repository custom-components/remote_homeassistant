"""The live websocket state path uses registry metadata without control calls."""
from homeassistant.helpers import entity_registry as er
from .conftest import REMOTE_UUID, setup_entry, state_of, wait_for


async def test_metadata_on_import_update_and_reload(hass, remote, config_entry):
    remote.states["number.timer"] = {"state": "0", "attributes": {"friendly_name": "Wrong full name"}}
    remote.registry_details = [{"entity_id": "number.timer", "device_id": "plug", "entity_category": "config"}]
    remote.devices = [{"id": "plug", "name": "Test plug"}]
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={
        **config_entry.options, "registry_metadata_entities": ["number.timer"],
        "registry_metadata_names": {"number.timer": "Timer"}})
    registry = er.async_get(hass)
    before = registry.async_get_or_create("number", "remote_homeassistant",
        f"{REMOTE_UUID[:16]}_number.garage_timer", suggested_object_id="garage_timer")
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "number.garage_timer") == "0")
    after = registry.async_get("number.garage_timer")
    assert after.id == before.id
    assert after.unique_id == before.unique_id
    assert after.entity_category == "config"
    assert after.device_id
    assert hass.states.get(after.entity_id).attributes["friendly_name"] == "Timer"
    await remote.set_state("number.timer", "1", friendly_name="Wrong again")
    await wait_for(lambda: state_of(hass, after.entity_id) == "1")
    assert hass.states.get(after.entity_id).attributes["friendly_name"] == "Timer"
    await hass.config_entries.async_reload(config_entry.entry_id)
    await wait_for(lambda: state_of(hass, after.entity_id) == "1")
    assert registry.async_get(after.entity_id).device_id == after.device_id
    assert registry.async_get(after.entity_id).id == before.id
    assert remote.service_calls == []


async def test_opt_out_has_no_extra_registry_queries(hass, remote, config_entry):
    remote.states["number.timer"] = {"state": "0", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "number.garage_timer") == "0")
    assert remote.received["config/entity_registry/list"] == 0
    assert remote.received["config/device_registry/list"] == 0


async def test_refused_metadata_does_not_block_states(hass, remote, config_entry):
    remote.unknown_commands.update({"config/entity_registry/list", "config/device_registry/list"})
    remote.states["number.timer"] = {"state": "0", "attributes": {}}
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={
        **config_entry.options, "registry_metadata_entities": ["number.timer"]})
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "number.garage_timer") == "0")
    assert remote.service_calls == []
