"""Regression coverage for the second registry-metadata review."""
import asyncio
import json

import pytest
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity import EntityCategory

from custom_components.remote_homeassistant.connection import RemoteConnection
from custom_components.remote_homeassistant.registry_metadata import RegistryMetadata
from .conftest import connection_state, setup_entry, state_of, wait_for
from .test_registry_metadata import local, metadata
from .test_registry_metadata_link import configure


@pytest.mark.parametrize("category", [EntityCategory.CONFIG, EntityCategory.DIAGNOSTIC])
async def test_deselection_after_json_roundtrip(hass, config_entry, category):
    item = metadata(hass, config_entry)
    registry = er.async_get(hass)
    before = local(hass)
    registry.async_update_entity(before.entity_id, entity_category=category)
    item.apply("number.timer", registry.async_get(before.entity_id))
    saved = registry.async_get(before.entity_id).options["remote_homeassistant"]
    persisted = json.loads(json.dumps(dict(saved)))
    assert isinstance(persisted["registry_metadata"]["original"]["entity_category"], str)
    # Enum/string equality otherwise makes the registry keep the in-memory enum backup.
    registry.async_update_entity_options(before.entity_id, "remote_homeassistant", None)
    registry.async_update_entity_options(before.entity_id, "remote_homeassistant", persisted)
    hass.config_entries.async_update_entry(config_entry, options={})
    RegistryMetadata(hass, config_entry)
    restored = registry.async_get(before.entity_id)
    assert restored.entity_category is category
    assert restored.id == before.id
    assert restored.device_id is None


@pytest.mark.parametrize("device_edit", ["clear", "replace"])
@pytest.mark.parametrize("category_edit", [None, EntityCategory.DIAGNOSTIC])
async def test_local_edits_survive_reapply_reload_and_deselection(hass, remote, config_entry, device_edit, category_edit):
    configure(hass, remote, config_entry)
    await setup_entry(hass, config_entry)
    registry = er.async_get(hass)
    entity_id = "number.garage_timer"
    await wait_for(lambda: registry.async_get(entity_id) is not None and registry.async_get(entity_id).device_id)
    original_id = registry.async_get(entity_id).id
    device_id = None
    if device_edit == "replace":
        device_id = dr.async_get(hass).async_get_or_create(
            config_entry_id=config_entry.entry_id, identifiers={("remote_homeassistant", "local-choice")}).id
    registry.async_update_entity(entity_id, device_id=device_id, entity_category=category_edit)
    await remote.set_state("number.timer", "7")
    await wait_for(lambda: state_of(hass, entity_id) == "7")
    assert registry.async_get(entity_id).device_id == device_id
    assert registry.async_get(entity_id).entity_category is category_edit

    # Registry refresh must preserve local edits too, even if the source changes.
    previous = config_entry.runtime_data._metadata_task
    await wait_for(lambda: previous.done())
    remote.registry_entities[0]["ec"] = 1
    remote.devices[0]["model"] = "Changed upstream"
    await remote.push_event({"action": "update", "device_id": "plug"}, "device_registry_updated")
    await wait_for(lambda: config_entry.runtime_data._metadata_task is not previous)
    await config_entry.runtime_data._metadata_task
    assert registry.async_get(entity_id).device_id == device_id
    assert registry.async_get(entity_id).entity_category is category_edit

    await hass.config_entries.async_reload(config_entry.entry_id)
    await wait_for(lambda: state_of(hass, entity_id) == "7" and connection_state(hass) == "connected")
    await wait_for(lambda: config_entry.runtime_data._metadata_task is not None
        and config_entry.runtime_data._metadata_task.done())
    assert registry.async_get(entity_id).device_id == device_id
    assert registry.async_get(entity_id).entity_category is category_edit
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, "registry_metadata_entities": []})
    await hass.config_entries.async_reload(config_entry.entry_id)
    await wait_for(lambda: state_of(hass, entity_id) == "7" and connection_state(hass) == "connected")
    after = registry.async_get(entity_id)
    assert after.device_id == device_id
    assert after.entity_category is category_edit
    assert after.config_entry_id == config_entry.entry_id
    assert after.id == original_id


async def test_remote_changes_still_update_unmodified_fields(hass, config_entry):
    item = metadata(hass, config_entry)
    registry = er.async_get(hass)
    before = local(hass)
    item.apply("number.timer", before)
    first = registry.async_get(before.entity_id)
    item.entities["number.timer"] = {"device_id": "new", "entity_category": "diagnostic"}
    item.devices["new"] = {"name": "Replacement device"}
    item.apply("number.timer", first)
    after = registry.async_get(before.entity_id)
    assert after.device_id != first.device_id
    assert after.entity_category is EntityCategory.DIAGNOSTIC


async def test_registry_event_during_init_keeps_one_tracked_task(hass, remote, config_entry, monkeypatch):
    configure(hass, remote, config_entry)
    remote.devices[0]["labels"] = ["chosen"]
    remote.labels = {"chosen": "Chosen"}
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, "include_labels": ["chosen"]})
    read_placement = RemoteConnection._read_placement
    early = []
    running = []
    hold = asyncio.Event()

    async def blocked_metadata(self, subscribe=False):
        running.append(asyncio.current_task())
        await hold.wait()

    async def event_during_placement(self):
        result = await read_placement(self)
        if not early:
            self._registry_changed({"type": "event", "event": {"data": {"action": "update"}}})
            early.append(self._metadata_task)
            await asyncio.sleep(0)  # the event-started task is running before _init resumes
        return result

    monkeypatch.setattr(RemoteConnection, "_read_placement", event_during_placement)
    monkeypatch.setattr(RemoteConnection, "_refresh_metadata", blocked_metadata)
    try:
        await setup_entry(hass, config_entry)
        await wait_for(lambda: connection_state(hass) == "connected")
        assert config_entry.runtime_data._metadata_task is early[0]
        assert running == [early[0]]
        assert state_of(hass, "number.garage_timer") == "0"
        await hass.config_entries.async_unload(config_entry.entry_id)
        assert early[0].cancelled()
    finally:
        # Also clean up an orphan when run against the unfixed implementation.
        for task in {*early, *running}:
            task.cancel()
        await asyncio.gather(*early, *running, return_exceptions=True)


async def test_change_during_a_malformed_reply_is_read_again(hass, remote, config_entry, monkeypatch):
    """A change that comes in while a reply cannot be used is not lost: it is read on the next pass."""
    configure(hass, remote, config_entry)
    answer, devices, malformed = remote._handle, remote.devices, []

    async def change_while_answering(ws, msg):
        if msg["type"] != "config/device_registry/list" or malformed:
            return await answer(ws, msg)
        malformed.append(msg)
        await remote.push_event({"action": "update", "device_id": "plug"}, "device_registry_updated")
        remote.devices = [{}]  # no id
        await answer(ws, msg)
        remote.devices = devices

    monkeypatch.setattr(remote, "_handle", change_while_answering)
    await setup_entry(hass, config_entry)
    registry = er.async_get(hass)
    await wait_for(lambda: (entry := registry.async_get("number.garage_timer")) is not None and entry.device_id)
    await wait_for(config_entry.runtime_data._metadata_task.done)
    assert remote.received["config/device_registry/list"] == 2


async def test_malformed_reply_alone_is_not_asked_again(hass, remote, config_entry):
    configure(hass, remote, config_entry)
    remote.devices = [{}]
    await setup_entry(hass, config_entry)
    await wait_for(lambda: remote.received["config/device_registry/list"] == 1)
    await wait_for(config_entry.runtime_data._metadata_task.done)
    await remote.set_state("number.timer", "3")
    await wait_for(lambda: state_of(hass, "number.garage_timer") == "3")
    assert remote.received["config/device_registry/list"] == 1
    assert remote.connection_count == 1
