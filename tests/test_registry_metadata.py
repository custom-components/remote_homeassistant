"""Remote registry metadata is opt-in and preserves local entity identity."""
from types import SimpleNamespace
import pytest
from homeassistant.helpers import device_registry as dr, entity_registry as er
from custom_components.remote_homeassistant.registry_metadata import RegistryMetadata


def metadata(hass, config_entry, **options):
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={
        **config_entry.options,
        "registry_metadata_entities": ["number.timer", "switch.pump"],
        **options,
    })
    result = RegistryMetadata(hass, config_entry)
    result.entities = {
        "number.timer": {"device_id": "plug", "entity_category": "config"},
        "switch.pump": {"device_id": "plug", "entity_category": None},
    }
    result.devices = {"plug": {"name": "Plug", "name_by_user": "User plug", "manufacturer": "Maker", "model": "M"}}
    return result


@pytest.mark.parametrize("category", [None, "config", "diagnostic", "unknown"])
async def test_category(hass, config_entry, category):
    item = metadata(hass, config_entry)
    item.entities["number.timer"]["entity_category"] = category
    properties = item.registration("number.timer", {})
    assert properties["entity_category"] == (category if category in ("config", "diagnostic") else None)
    assert properties["config_entry"] is config_entry
    assert properties["has_entity_name"] is False


async def test_shared_device_and_existing_identity(hass, config_entry):
    item = metadata(hass, config_entry)
    registry = er.async_get(hass)
    before = registry.async_get_or_create("number", "remote_homeassistant", "original", suggested_object_id="timer")
    properties = item.registration("number.timer", {})
    after = registry.async_get_or_create("number", "remote_homeassistant", "original", **properties)
    assert (after.entity_id, after.id, after.unique_id) == (before.entity_id, before.id, before.unique_id)
    assert after.device_id == item.registration("switch.pump", {})["device_id"]
    device = dr.async_get(hass).async_get(after.device_id)
    assert device.name == "User plug"
    assert device.manufacturer == "Maker"
    assert device.model == "M"
    assert item.registration("number.timer", {})["device_id"] == after.device_id


async def test_missing_devices_and_entities(hass, config_entry):
    item = metadata(hass, config_entry)
    item.devices = {}
    assert item.registration("number.timer", {})["device_id"] is None
    item.entities = {}
    assert item.registration("number.timer", {}) == {}


async def test_opt_in_only(hass, config_entry):
    item = metadata(hass, config_entry)
    attrs = {"friendly_name": "Unchanged"}
    assert item.registration("sensor.other", attrs) == {}
    assert attrs == {"friendly_name": "Unchanged"}
    assert not RegistryMetadata(hass, SimpleNamespace(options={})).enabled


async def test_full_names(hass, config_entry):
    item = metadata(hass, config_entry, registry_metadata_names={"number.timer": "Proper Timer"})
    attrs = {"friendly_name": "Prefixed Prefixed Timer"}
    item.registration("number.timer", attrs)
    assert attrs["friendly_name"] == "Proper Timer"
    attrs = {"friendly_name": "Source pump"}
    item.registration("switch.pump", attrs)
    assert attrs["friendly_name"] == "Source pump"


async def test_device_ids_are_namespaced(hass, config_entry):
    item = metadata(hass, config_entry)
    device = item.registration("number.timer", {})["device_id"]
    other = RegistryMetadata(hass, SimpleNamespace(entry_id=config_entry.entry_id, unique_id="other", options=config_entry.options))
    other.entities, other.devices = item.entities, item.devices
    assert other.registration("number.timer", {})["device_id"] != device


async def test_reconnect_reuses_device(hass, config_entry):
    item = metadata(hass, config_entry)
    first = item.registration("number.timer", {})["device_id"]
    reconnected = RegistryMetadata(hass, config_entry)
    reconnected.entities, reconnected.devices = item.entities, item.devices
    assert reconnected.registration("number.timer", {})["device_id"] == first
