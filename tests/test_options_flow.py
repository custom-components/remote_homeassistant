"""The options form: the only way UI users change what is relayed."""
from __future__ import annotations

import pytest
import voluptuous as vol
from homeassistant import data_entry_flow

from custom_components.remote_homeassistant.const import (
    CONF_INCLUDE_DOMAINS,
    CONF_INCLUDE_ENTITIES,
)

from .conftest import setup_entry, state_of, wait_for


async def _connected(hass, remote, config_entry, **options):
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    remote.states["light.desk"] = {"state": "on", "attributes": {}}
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, **options})
    await setup_entry(hass, config_entry)
    remote_connection = hass.data["remote_homeassistant"][config_entry.entry_id]["remote_connection"]
    await wait_for(lambda: len(remote_connection._all_entity_names) == 2)


async def test_change_the_filters(hass, remote, config_entry):
    await _connected(hass, remote, config_entry)

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["step_id"] == "init"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"entity_prefix": "garage_", "service_prefix": "garage_"}
    )
    assert result["step_id"] == "domain_entity_filters"
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"include_domains": ["switch"]})
    assert result["step_id"] == "general_filters"
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["step_id"] == "events"
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert config_entry.options["include_domains"] == ["switch"]

    # saving reloads the entry: the link comes back with the new filter
    await wait_for(lambda: remote.connection_count == 2)
    await remote.set_state("switch.pump", "off")
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "off")
    assert hass.states.get("light.garage_desk") is None


async def test_entity_globs_are_not_listed_as_domains(hass, remote, config_entry):
    await _connected(hass, remote, config_entry, include_entities=["*_battery"])

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"entity_prefix": "garage_", "service_prefix": "garage_"}
    )
    assert result["step_id"] == "domain_entity_filters"

    validators = {
        key.key: value
        for key, value in result["data_schema"].schema.items()
    }
    assert "*_battery" in validators[CONF_INCLUDE_ENTITIES].options
    assert "*_battery" not in validators[CONF_INCLUDE_DOMAINS].options


@pytest.mark.xfail(strict=True, reason="#362: saved values the remote no longer lists are rejected", raises=vol.Invalid)
async def test_saved_values_the_remote_no_longer_lists_can_be_kept(hass, remote, config_entry):
    """The remote dropped a service, a domain or an entity: the user must still save the form."""
    await _connected(
        hass,
        remote,
        config_entry,
        services=["script.old_script"],
        include_domains=["vacuum"],
    )

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"entity_prefix": "garage_", "service_prefix": "garage_", "services": ["script.old_script"]},
    )
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"include_domains": ["vacuum"]})
    assert result["step_id"] == "general_filters"
