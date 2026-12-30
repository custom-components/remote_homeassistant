"""How many decimals a relayed number shows: as on the remote, or as chosen here (#231)."""
from __future__ import annotations

import pytest
from homeassistant.helpers import entity_registry as er

from .conftest import setup_entry, state_of, wait_for

TEMP = "sensor.garage_temp"


def _shown(hass, entity_id=TEMP):
    """The decimals the frontend is told."""
    entry = er.async_get(hass).async_get(entity_id)
    return entry and entry._as_display_dict.get("dp")


def _sensor(remote, **options):
    remote.states["sensor.temp"] = {"state": "12.3456789", "attributes": {"unit_of_measurement": "°C"}}
    remote.registry_ids["sensor.temp"] = "id-temp"
    remote.registry_options["sensor.temp"] = {"sensor": options, "conversation": {"should_expose": False}}


async def _change(remote, **options):
    _sensor(remote, **options)
    await remote.push_event(
        {"action": "update", "entity_id": "sensor.temp", "changes": {"options": {}}}, "entity_registry_updated")


@pytest.mark.parametrize(
    ("options", "decimals"),
    [({"suggested_display_precision": 1}, 1), ({"display_precision": 0, "suggested_display_precision": 1}, 0), ({}, None)],
    ids=["the integration's", "the user's, there", "none"],
)
async def test_decimals_of_the_remote(hass, remote, config_entry, options, decimals):
    _sensor(remote, **options)
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: config_entry.runtime_data._source_ids.get("sensor.temp") == "id-temp")
    assert _shown(hass) == decimals
    assert state_of(hass, TEMP) == "12.3456789"  # the value itself is not rounded
    assert "conversation" not in er.async_get(hass).async_get(TEMP).options


async def test_decimals_changed_on_the_remote(hass, remote, config_entry):
    _sensor(remote, suggested_display_precision=1)
    await setup_entry(hass, config_entry)
    await wait_for(lambda: _shown(hass) == 1)
    await _change(remote, suggested_display_precision=1, display_precision=3)
    await wait_for(lambda: _shown(hass) == 3)
    await _change(remote)
    await wait_for(lambda: _shown(hass) is None)
    assert remote.connection_count == 1


async def test_decimals_of_a_sensor_first_left_out_by_a_threshold(hass, remote, config_entry):
    """Asked about when it appears, registered only once a value passes the filter."""
    remote.states["sensor.other"] = {"state": "1", "attributes": {}}
    remote.registry_ids["sensor.other"] = "id-other"
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, "filter": [{"above": 100}]})
    await setup_entry(hass, config_entry)
    await wait_for(lambda: config_entry.runtime_data._source_ids.get("sensor.other") == "id-other")
    _sensor(remote, suggested_display_precision=1)
    del remote.states["sensor.temp"]
    await remote.set_state("sensor.temp", "150.123")
    await wait_for(lambda: "sensor.temp" in remote.asked_about)
    await remote.set_state("sensor.other", "2")
    await wait_for(lambda: state_of(hass, "sensor.garage_other") == "2")
    assert _shown(hass) is None
    await remote.set_state("sensor.temp", "50.123")
    await wait_for(lambda: state_of(hass, TEMP) == "50.123")
    assert _shown(hass) == 1


async def test_decimals_chosen_here_win(hass, remote, config_entry):
    _sensor(remote, suggested_display_precision=1)
    await setup_entry(hass, config_entry)
    await wait_for(lambda: _shown(hass) == 1)
    er.async_get(hass).async_update_entity_options(TEMP, "sensor", {"suggested_display_precision": 1, "display_precision": 4})
    await _change(remote, suggested_display_precision=2)
    await wait_for(lambda: er.async_get(hass).async_get(TEMP).options["sensor"].get("suggested_display_precision") == 2)
    assert _shown(hass) == 4


async def test_decimals_are_asked_once(hass, remote, config_entry):
    """On a metered link, a reconnection does not ask what is already known."""
    _sensor(remote, suggested_display_precision=1)
    await setup_entry(hass, config_entry)
    await wait_for(lambda: _shown(hass) == 1)
    await remote.drop()
    await wait_for(lambda: remote.connection_count == 2 and state_of(hass, TEMP) == "12.3456789")
    remote.states["sensor.new"] = {"state": "1.23456", "attributes": {}}  # added later, with its decimals
    remote.registry_ids["sensor.new"], remote.registry_options["sensor.new"] = "id-new", {"sensor": {"display_precision": 2}}
    await remote.set_state("sensor.new", "1.23457")
    await remote.push_entities("sensor.new", {"a": {"sensor.new": remote._short(remote.states["sensor.new"])}})
    await wait_for(lambda: _shown(hass, "sensor.garage_new") == 2)
    assert remote.asked_about == ["sensor.temp", "sensor.new"]
    assert _shown(hass) == 1
