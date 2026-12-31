"""Metadata updates preserve identity and can be undone across reloads."""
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
    result.devices = {"plug": {"name": "Plug", "manufacturer": "Maker", "model": "M"}}
    return result


def local(hass, domain="number", unique_id="original"):
    return er.async_get(hass).async_get_or_create(domain, "remote_homeassistant", unique_id)


@pytest.mark.parametrize("category", [None, "config", "diagnostic", "unknown"])
async def test_category(hass, config_entry, category):
    item = metadata(hass, config_entry)
    item.entities["number.timer"]["entity_category"] = category
    before = local(hass)
    item.apply("number.timer", before)
    after = er.async_get(hass).async_get(before.entity_id)
    assert after.entity_category == (category if category in ("config", "diagnostic") else None)
    assert after.config_entry_id is None  # not its business: registry_ids.py sets it


async def test_shared_device_and_existing_identity(hass, config_entry):
    item = metadata(hass, config_entry)
    registry = er.async_get(hass)
    before = local(hass)
    item.apply("number.timer", before)
    after = registry.async_get(before.entity_id)
    other = local(hass, "switch", "pump")
    item.apply("switch.pump", other)
    assert (after.entity_id, after.id, after.unique_id) == (before.entity_id, before.id, before.unique_id)
    assert after.device_id == registry.async_get(other.entity_id).device_id
    device = dr.async_get(hass).async_get(after.device_id)
    assert (device.name, device.manufacturer, device.model) == ("Plug", "Maker", "M")


async def test_opt_in_only(hass, config_entry):
    item = metadata(hass, config_entry)
    before = local(hass)
    item.apply("sensor.other", before)
    assert er.async_get(hass).async_get(before.entity_id) is before
    assert not RegistryMetadata(hass, SimpleNamespace(options={}, entry_id="other")).enabled


async def test_reconnect_refreshes_device_and_preserves_user_name(hass, config_entry):
    item = metadata(hass, config_entry)
    registry = er.async_get(hass)
    before = local(hass)
    item.apply("number.timer", before)
    device_id = registry.async_get(before.entity_id).device_id
    dr.async_get(hass).async_update_device(device_id, name_by_user="Local name")
    item.snapshot(
        {"entity_categories": {"0": "config"}, "entities": [{"ei": "number.timer", "di": "plug", "ec": 0}]},
        {"plug": {"name": "Changed", "model": "New model", "sw_version": "2"}},
    )
    item.apply("number.timer", registry.async_get(before.entity_id))
    device = dr.async_get(hass).async_get(device_id)
    assert (device.name, device.model, device.sw_version, device.name_by_user) == ("Changed", "New model", "2", "Local name")
    assert registry.async_get(before.entity_id).device_id == device_id


async def test_refusal_preserves_link_but_successful_removal_clears_it(hass, config_entry):
    item = metadata(hass, config_entry)
    registry = er.async_get(hass)
    before = local(hass)
    item.apply("number.timer", before)
    first = registry.async_get(before.entity_id)
    item.snapshot(None, None)
    item.apply("number.timer", first)
    assert registry.async_get(before.entity_id).device_id == first.device_id
    item.snapshot(None, {})
    item.apply("number.timer", registry.async_get(before.entity_id))
    assert registry.async_get(before.entity_id).device_id is None


async def test_deselection_restores_metadata_and_keeps_local_edits(hass, config_entry):
    item = metadata(hass, config_entry)
    registry = er.async_get(hass)
    before = local(hass)
    registry.async_update_entity(before.entity_id, name="Local timer")
    item.apply("number.timer", registry.async_get(before.entity_id))
    registry.async_update_entity(before.entity_id, entity_category=None)
    hass.config_entries.async_update_entry(config_entry, options={"registry_metadata_entities": []})
    RegistryMetadata(hass, config_entry)
    after = registry.async_get(before.entity_id)
    assert (after.id, after.unique_id) == (before.id, before.unique_id)
    assert after.device_id is None
    assert after.config_entry_id is None
    assert after.entity_category is None
    assert after.name == "Local timer"
    assert not after.options.get("remote_homeassistant")


@pytest.mark.parametrize("categories", [{"0": "diagnostic"}, ["diagnostic"]])
async def test_compact_categories(hass, config_entry, categories):
    item = metadata(hass, config_entry)
    item.snapshot({"entity_categories": categories, "entities": [{"ei": "number.timer", "ec": 0}]}, {})
    before = local(hass)
    item.apply("number.timer", before)
    assert er.async_get(hass).async_get(before.entity_id).entity_category == "diagnostic"


async def test_device_ids_are_namespaced(hass, config_entry):
    item = metadata(hass, config_entry)
    first = item.device("plug")
    other = RegistryMetadata(hass, SimpleNamespace(entry_id=config_entry.entry_id, unique_id="other", options=config_entry.options))
    other.devices = item.devices
    assert other.device("plug") != first


async def test_deselection_restores_original_category_and_device(hass, config_entry):
    from homeassistant.helpers.entity import EntityCategory
    item = metadata(hass, config_entry)
    registry = er.async_get(hass)
    before = local(hass)
    original_device = dr.async_get(hass).async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={("remote_homeassistant", "original-device")})
    registry.async_update_entity(before.entity_id, entity_category=EntityCategory.DIAGNOSTIC, device_id=original_device.id)
    item.apply("number.timer", registry.async_get(before.entity_id))
    assert registry.async_get(before.entity_id).device_id != original_device.id
    hass.config_entries.async_update_entry(config_entry, options={})
    RegistryMetadata(hass, config_entry)
    after = registry.async_get(before.entity_id)
    assert after.entity_category is EntityCategory.DIAGNOSTIC
    assert after.device_id == original_device.id
    assert after.id == before.id


async def test_a_copied_device_deleted_here_is_made_again_when_an_entity_needs_it(hass, config_entry):
    item = metadata(hass, config_entry)
    registry, devices = er.async_get(hass), dr.async_get(hass)
    first = local(hass)
    item.apply("number.timer", first)
    device = devices.async_get(registry.async_get(first.entity_id).device_id)
    registry.async_remove(first.entity_id)
    assert item.removable(device)
    devices.async_remove_device(device.id)
    again = local(hass, unique_id="again")
    item.apply("number.timer", again)
    assert devices.async_get(registry.async_get(again.entity_id).device_id).name == "Plug"
