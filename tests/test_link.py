"""The link to the remote instance: it must heal by itself, since nobody is on site."""
from __future__ import annotations

import asyncio
import logging

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, STATE_UNAVAILABLE
from homeassistant.helpers.service import SERVICE_DESCRIPTION_CACHE

from custom_components.remote_homeassistant import RemoteConnection, async_unload_entry

from .conftest import MockConfigEntry, cancel_retry_loops, connection_state, setup_entry, state_of, wait_for


async def test_relays_initial_states_and_updates(hass, remote, config_entry):
    remote.states["switch.pump"] = {"state": "on", "attributes": {"friendly_name": "Pump"}}
    await setup_entry(hass, config_entry)

    await wait_for(lambda: hass.states.get("switch.garage_pump") is not None)
    assert state_of(hass, "switch.garage_pump") == "on"
    assert connection_state(hass) == "connected"

    await remote.set_state("switch.pump", "off", friendly_name="Pump")
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "off")


@pytest.mark.xfail(strict=True, reason="#383, fixed by #402: the first connection is a tracked task", raises=TimeoutError)
async def test_remote_down_at_startup_does_not_block_home_assistant(hass, remote, config_entry):
    """A power cut at the remote site must not delay the main instance's start."""
    remote.available = False
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    try:
        async with asyncio.timeout(2):
            await hass.async_block_till_done()
    except TimeoutError:
        await cancel_retry_loops()
        raise
    assert config_entry.state is ConfigEntryState.LOADED

    remote.available = True
    await wait_for(lambda: hass.states.get("switch.garage_pump") is not None)
    assert connection_state(hass) == "connected"


async def test_reconnects_after_the_remote_restarts(hass, remote, config_entry):
    """The remote goes away for a while, then comes back with new states."""
    remote.states["sensor.temp"] = {"state": "12", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: hass.states.get("sensor.garage_temp") is not None)

    remote.available = False
    await remote.drop()
    await wait_for(lambda: remote.discovery_count >= 4)  # it keeps trying
    remote.states["sensor.temp"] = {"state": "14", "attributes": {}}
    remote.available = True

    await wait_for(lambda: state_of(hass, "sensor.garage_temp") == "14")
    assert remote.connection_count == 2
    assert len(remote.connections) == 1
    await remote.set_state("sensor.temp", "15")
    await wait_for(lambda: state_of(hass, "sensor.garage_temp") == "15")


async def test_silent_link_is_closed_and_reopened(hass, remote, config_entry):
    """A 4G link can stay open while nothing goes through; the heartbeat must notice."""
    remote.states["sensor.temp"] = {"state": "12", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: remote.connection_count == 1 and hass.states.get("sensor.garage_temp"))

    remote.answer_pings = False
    await wait_for(lambda: remote.connection_count == 2)
    remote.answer_pings = True
    await remote.set_state("sensor.temp", "13")
    await wait_for(lambda: state_of(hass, "sensor.garage_temp") == "13")


async def test_revoked_token_never_connects(hass, remote, config_entry):
    """A revoked token needs the user: no connection, and the sensor says so."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, data={**config_entry.data, "access_token": "revoked"}
    )
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)

    await wait_for(lambda: remote.discovery_count >= 3)
    assert remote.connection_count == 0
    assert connection_state(hass) != "connected"
    assert hass.states.get("switch.garage_pump") is None


async def test_unload_closes_the_link_and_removes_the_states(hass, remote, config_entry):
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: hass.states.get("switch.garage_pump") is not None)

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await wait_for(lambda: not remote.connections)
    assert hass.states.get("switch.garage_pump") is None


async def test_unload_while_the_remote_is_down_stops_the_retries(hass, remote, config_entry):
    """Editing the options while the remote is down reloads the entry: the old link must stop."""
    remote.available = False
    await setup_entry(hass, config_entry)
    await wait_for(lambda: remote.discovery_count >= 2)

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    attempts = remote.discovery_count
    await asyncio.sleep(0.3)
    assert remote.discovery_count == attempts


@pytest.mark.xfail(strict=True, reason="Fixed by #402: an exception in a handler ends the receive loop", raises=(TimeoutError, ValueError))
async def test_a_message_it_cannot_handle_does_not_kill_the_link(hass, remote, config_entry):
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: hass.states.get("switch.garage_pump") is not None)

    await remote.push_event({"entity_id": "not an entity id", "new_state": {"state": "x", "attributes": {}}})
    await remote.set_state("switch.pump", "off")
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "off", timeout=2)


@pytest.mark.xfail(strict=True, reason="#190, fixed by #402: KeyError on the service description cache", raises=(TimeoutError, KeyError))
async def test_updates_flow_before_any_service_description_was_loaded(hass, remote, config_entry):
    """Right after a restart, nothing has asked Home Assistant for service descriptions yet."""
    hass.data.pop(SERVICE_DESCRIPTION_CACHE)
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: hass.states.get("switch.garage_pump") is not None)

    await remote.set_state("switch.pump", "off")
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "off", timeout=2)


@pytest.mark.xfail(strict=True, reason="#319, fixed by #403: entities are deleted while disconnected", raises=AssertionError)
async def test_entities_stay_unavailable_while_disconnected(hass, remote, config_entry):
    """Automations and dashboards must keep their entities through an outage."""
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: hass.states.get("switch.garage_pump") is not None)

    remote.available = False
    await remote.drop()
    await wait_for(lambda: connection_state(hass) != "connected")
    state = hass.states.get("switch.garage_pump")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.xfail(strict=True, reason="Fixed by #402: every retry logs a traceback", raises=AssertionError)
async def test_an_outage_is_logged_once(hass, remote, config_entry, caplog):
    """A remote down for a night must not write thousands of tracebacks."""
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: hass.states.get("switch.garage_pump") is not None)

    caplog.clear()
    remote.available = False
    await remote.drop()
    await wait_for(lambda: remote.discovery_count >= 10)
    problems = [r for r in caplog.records if r.levelno >= logging.WARNING and r.name.startswith("custom_components")]
    assert len(problems) <= 1, [r.getMessage() for r in problems]


async def test_remote_without_the_integration_is_retried(hass, remote, config_entry):
    """The remote's integration was removed or is being updated: wait, then connect."""
    remote.discovery_status = 404
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: remote.discovery_count >= 3)
    assert remote.connection_count == 0

    remote.discovery_status = 200
    await wait_for(lambda: hass.states.get("switch.garage_pump") is not None)


async def test_wrong_remote_instance_is_not_used(hass, remote, config_entry):
    """Another instance answering at that address (reinstalled remote, new DHCP lease)."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, unique_id="f" * 32)
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: remote.discovery_count >= 3)
    assert remote.connection_count == 0
    assert hass.states.get("switch.garage_pump") is None
    assert config_entry.runtime_data


async def test_reload_reconnects(hass, remote, config_entry):
    """Saving the options reloads the entry; the link must come back by itself."""
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: hass.states.get("switch.garage_pump") is not None)

    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await wait_for(lambda: remote.connection_count == 2)
    await remote.set_state("switch.pump", "off")
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "off")


async def test_reconnections_keep_a_single_shutdown_listener(hass, remote, config_entry):
    """One listener per link: each reconnection or reload used to add one that stayed until shutdown."""
    await setup_entry(hass, config_entry)
    await wait_for(lambda: remote.connection_count == 1)
    link = config_entry.runtime_data
    await wait_for(lambda: link._remove_stop_listener is not None)
    listeners = hass.bus.async_listeners().get(EVENT_HOMEASSISTANT_STOP, 0)

    await remote.drop()
    await wait_for(lambda: remote.connection_count == 2)
    await wait_for(lambda: connection_state(hass) == "connected")
    assert hass.bus.async_listeners().get(EVENT_HOMEASSISTANT_STOP, 0) == listeners

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    assert hass.bus.async_listeners().get(EVENT_HOMEASSISTANT_STOP, 0) == listeners - 1


async def test_shutdown_stops_the_link_once(hass, remote, config_entry, caplog):
    await setup_entry(hass, config_entry)
    await wait_for(lambda: connection_state(hass) == "connected")
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await wait_for(lambda: not remote.connections)
    await hass.async_block_till_done()
    assert config_entry.runtime_data._remove_stop_listener is None
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]  # no "unknown listener" at unload


async def test_a_refused_platform_unload_keeps_the_link_working(hass, remote, config_entry, monkeypatch):
    """The entry stays loaded when its platforms refuse to unload: the link must not be left dead."""
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "on")

    async def refuse(entry, platforms):
        return False

    monkeypatch.setattr(hass.config_entries, "async_unload_platforms", refuse)
    assert await async_unload_entry(hass, config_entry) is False
    assert remote.connection_count == 1 and remote.connections
    await remote.set_state("switch.pump", "off")
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "off")
    monkeypatch.undo()  # the fixtures unload the entry for real


async def test_an_entry_without_verify_ssl_checks_the_certificate(hass, config_entry):
    """The fallback matches the default of the YAML schema and the config flow."""
    data = {key: value for key, value in config_entry.data.items() if key != "verify_ssl"}
    entry = MockConfigEntry(domain=config_entry.domain, unique_id=config_entry.unique_id, data=data)
    assert RemoteConnection(hass, entry)._verify_ssl is True
