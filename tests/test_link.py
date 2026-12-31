"""The link to the remote instance: it must heal by itself, since nobody is on site."""
from __future__ import annotations

import asyncio
import logging

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, STATE_UNAVAILABLE
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service import SERVICE_DESCRIPTION_CACHE

from custom_components.remote_homeassistant import async_unload_entry, connection, rest_api

try:
    from pytest_homeassistant.common import async_mock_service
except ImportError:
    from pytest_homeassistant_custom_component.common import async_mock_service

from .conftest import MockConfigEntry, cancel_retry_loops, connection_state, setup_entry, state_of, wait_for


async def test_relays_initial_states_and_updates(hass, remote, config_entry):
    remote.states["switch.pump"] = {"state": "on", "attributes": {"friendly_name": "Pump"}}
    await setup_entry(hass, config_entry)

    await wait_for(lambda: hass.states.get("switch.garage_pump") is not None)
    assert state_of(hass, "switch.garage_pump") == "on"
    await wait_for(lambda: connection_state(hass) == "connected")  # once the states are read

    await remote.set_state("switch.pump", "off", friendly_name="Pump")
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "off")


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
    await wait_for(lambda: connection_state(hass) == "connected")  # once the states are read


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


async def test_connectivity_sensor_follows_the_link(hass, remote, config_entry):
    """One state to watch in an automation, off whatever the reason (#221)."""
    remote.available = False
    await setup_entry(hass, config_entry)
    seen = []
    hass.bus.async_listen("state_changed", lambda event: seen.append(event.data["new_state"].state)
                          if event.data["entity_id"] == "binary_sensor.garage_connectivity" else None)
    assert state_of(hass, "binary_sensor.garage_connectivity") == "off"
    remote.available = True
    await wait_for(lambda: state_of(hass, "binary_sensor.garage_connectivity") == "on")
    assert connection_state(hass) == "connected"
    await remote.drop()
    await wait_for(lambda: seen[-2:] == ["off", "on"])
    assert seen == ["on", "off", "on"]  # one change per drop, whatever the steps of the retry


async def test_silent_link_is_closed_and_reopened(hass, remote, config_entry):
    """A 4G link can stay open while nothing goes through; the heartbeat must notice."""
    remote.states["sensor.temp"] = {"state": "12", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: remote.connection_count == 1 and hass.states.get("sensor.garage_temp"))

    remote.answer_pings = False
    await wait_for(lambda: remote.connection_count == 2)
    remote.answer_pings = True
    assert config_entry.runtime_data.event_counts["heartbeat_timeout"] == 1  # what the diagnostics count per day
    await wait_for(lambda: state_of(hass, "sensor.garage_temp") == "12")  # back from unavailable
    await remote.set_state("sensor.temp", "13")
    await wait_for(lambda: state_of(hass, "sensor.garage_temp") == "13")


async def test_revoked_token_stops_the_attempts(hass, remote, config_entry):
    """A revoked token needs the user. Trying again could get this instance banned by the remote."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, data={**config_entry.data, "access_token": "revoked"}
    )
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)

    await wait_for(lambda: connection_state(hass) == "auth_invalid")
    await asyncio.sleep(0.3)
    assert remote.discovery_count == 1
    assert remote.connection_count == 0
    assert hass.states.get("switch.garage_pump") is None
    flows = hass.config_entries.flow.async_progress_by_handler("remote_homeassistant")
    assert [flow["context"]["source"] for flow in flows] == ["reauth"]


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


@pytest.mark.parametrize("filtered_on_the_remote", [True, False])
async def test_a_message_it_cannot_handle_does_not_kill_the_link(hass, remote, config_entry, filtered_on_the_remote):
    if not filtered_on_the_remote:
        remote.unknown_commands = {"subscribe_entities"}
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: hass.states.get("switch.garage_pump") is not None)

    await remote.push_event({"entity_id": "not an entity id", "new_state": {"state": "x", "attributes": {}}})
    await remote.push_entities("switch.pump", {"a": {"switch.other": "not a state"}})
    await remote.set_state("switch.pump", "off")
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "off", timeout=2)


async def test_updates_flow_before_any_service_description_was_loaded(hass, remote, config_entry):
    """Right after a restart, nothing has asked Home Assistant for service descriptions yet."""
    hass.data.pop(SERVICE_DESCRIPTION_CACHE)
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: hass.states.get("switch.garage_pump") is not None)

    await remote.set_state("switch.pump", "off")
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "off", timeout=2)


async def test_entities_stay_unavailable_while_disconnected(hass, remote, config_entry):
    """Automations and dashboards must keep their entities through an outage."""
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: connection_state(hass) == "connected")  # once the states are read

    remote.available = False
    await remote.drop()
    await wait_for(lambda: connection_state(hass) != "connected")
    state = hass.states.get("switch.garage_pump")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


async def test_an_outage_is_logged_once(hass, remote, config_entry, caplog):
    """A remote down for a night must not write thousands of tracebacks."""
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: connection_state(hass) == "connected")  # its log line written

    caplog.clear()
    remote.available = False
    await remote.drop()
    await wait_for(lambda: remote.discovery_count >= 10)
    remote.available = True
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "on" and connection_state(hass) == "connected")

    ours = [r for r in caplog.records if r.levelno >= logging.INFO and r.name.startswith("custom_components")]
    assert [(r.levelname, r.getMessage().split(" remote ")[0]) for r in ours] == [
        ("INFO", "link to"),
        ("INFO", "connected to"),
    ]


async def test_remote_without_the_integration_is_retried(hass, remote, config_entry):
    """The remote's integration was removed or is being updated: wait, then connect."""
    remote.discovery_status = 404
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: remote.discovery_count >= 3)
    assert remote.connection_count == 0

    remote.discovery_status = 200
    await wait_for(lambda: hass.states.get("switch.garage_pump") is not None)


async def test_wrong_remote_instance_is_not_used(hass, remote, config_entry, caplog):
    """Another instance answering at that address (reinstalled remote, new DHCP lease)."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, unique_id="f" * 32)
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: remote.discovery_count >= 3)
    assert remote.connection_count == 0
    assert hass.states.get("switch.garage_pump") is None
    assert config_entry.runtime_data
    # the user must act: a warning, unlike an outage; once, not at each retry
    logged = [r.levelname for r in caplog.records if r.levelno >= logging.INFO and "another Home" in r.getMessage()]
    assert logged == ["WARNING"]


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


async def test_connection_attempt_that_times_out_is_retried(hass, remote, config_entry, monkeypatch):
    """A timeout is not an aiohttp error: it used to end the retries for good."""
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    session = async_get_clientsession(hass, False)
    ws_connect, attempts = session.ws_connect, []

    async def _slow(*args, **kwargs):
        attempts.append(1)
        if len(attempts) < 3:
            raise TimeoutError
        return await ws_connect(*args, **kwargs)

    monkeypatch.setattr(type(session), "ws_connect", lambda self, *args, **kwargs: _slow(*args, **kwargs))
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "on")
    assert config_entry.runtime_data.event_counts["connect_failed"] == 2


async def test_reloads_during_an_outage_leave_one_link(hass, remote, config_entry):
    """Two links would send every command twice: a toggle would do nothing."""
    remote.available = False
    remote.states["light.desk"] = {"state": "off", "attributes": {}}
    await setup_entry(hass, config_entry)
    for _ in range(3):  # the user edits the options while the remote is down
        await wait_for(lambda: remote.discovery_count >= 1)
        assert await hass.config_entries.async_reload(config_entry.entry_id)

    remote.available = True
    await wait_for(lambda: state_of(hass, "light.garage_desk") == "off")
    await asyncio.sleep(0.3)
    assert len(remote.connections) == 1
    assert remote.connection_count == 1

    async_mock_service(hass, "light", "toggle")
    await hass.services.async_call("light", "toggle", {"entity_id": "light.garage_desk"}, blocking=True)
    await wait_for(lambda: remote.service_calls)
    await asyncio.sleep(0.1)
    assert len(remote.service_calls) == 1  # one command, one call on the remote


async def test_remote_that_never_sends_its_states_is_reconnected(hass, remote, config_entry, monkeypatch):
    """Connected with no entity would look fine on the sensor and relay nothing."""
    monkeypatch.setattr(connection, "LIST_TIMEOUT", 0.2)
    remote.unknown_commands = {"subscribe_entities"}  # before 2024.9: the states come as a list
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    remote.answer_states = False
    await setup_entry(hass, config_entry)
    await wait_for(lambda: remote.connection_count >= 2)
    remote.answer_states = True
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "on")


async def test_token_refused_by_the_websocket_stops_the_attempts(hass, remote, config_entry):
    """The discovery page answers, the websocket says no: same end, no retry."""
    remote.websocket_token = "another"
    await setup_entry(hass, config_entry)
    await wait_for(lambda: connection_state(hass) == "auth_invalid")
    await asyncio.sleep(0.3)
    assert remote.discovery_count == 1
    assert hass.config_entries.flow.async_progress_by_handler("remote_homeassistant")


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        ({"location_name": "Old"}, "UnsupportedVersion"),
        (["not", "a", "dict"], "BadResponse"),
    ],
)
async def test_unusable_discovery_answers_are_retried(hass, remote, config_entry, body, detail):
    remote.discovery_body = body
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: remote.discovery_count >= 2)
    assert detail in config_entry.runtime_data.history[0]["detail"]

    remote.discovery_body = None
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "on")


async def test_something_else_than_home_assistant_on_the_websocket_is_retried(hass, remote, config_entry):
    remote.websocket_hello = "hello"
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    link = config_entry.runtime_data
    await wait_for(lambda: link.event_counts["connect_failed"] >= 2)
    assert link.history[-1]["detail"] == "unexpected answer: hello"

    remote.websocket_hello = "auth_required"
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "on")


async def test_answers_are_not_kept_once_received(hass, remote, config_entry):
    """Each command used to leave its handler behind: megabytes a day on a link that pings."""
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "on")
    link = config_entry.runtime_data
    await wait_for(lambda: not link._pending)
    for _ in range(100):
        await link.call("get_services")
    assert not link._pending
    assert len(link._subscriptions) == 3  # states, registry, repairs


async def test_a_bug_in_the_link_is_logged_once_and_retried(hass, remote, config_entry, monkeypatch, caplog):
    """Nobody is on site to restart: even our own mistakes must not end the link."""
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    discovery, failures = connection.async_get_discovery_info, []

    async def _broken(*args):
        if len(failures) < 3:
            failures.append(1)
            raise RuntimeError("boom")
        return await discovery(*args)

    monkeypatch.setattr(connection, "async_get_discovery_info", _broken)
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "on")
    errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(errors) == 1
    assert 'File "' in errors[0]  # where it was raised, for the bug report
    assert config_entry.runtime_data.event_counts["error"] == 3


async def test_a_bug_while_reading_the_actions_keeps_the_link(hass, remote, config_entry, monkeypatch, caplog):
    """Logged once; the states keep flowing and the link is not reopened in a loop."""
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}

    async def _broken(self):
        raise RuntimeError("boom")

    monkeypatch.setattr(connection.ProxyServices, "load", _broken)
    await setup_entry(hass, config_entry)
    await wait_for(lambda: "unexpected error while reading the states" in caplog.text)

    await remote.set_state("switch.pump", "off")
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "off")
    assert remote.connection_count == 1
    assert caplog.text.count("RuntimeError: boom") == 1


async def test_remote_without_a_prefix_keeps_its_entity_ids(hass, remote, config_entry):
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={"service_prefix": "garage_"})
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "switch.pump") == "on")


async def test_entity_removed_on_the_remote_during_an_outage_goes_away(hass, remote, config_entry):
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    remote.states["switch.old"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "switch.garage_old") == "on")

    remote.available = False
    await remote.drop()
    await wait_for(lambda: state_of(hass, "switch.garage_old") == STATE_UNAVAILABLE)
    del remote.states["switch.old"]
    remote.available = True

    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "on")
    await wait_for(lambda: hass.states.get("switch.garage_old") is None)


async def test_unavailable_entities_keep_their_attributes(hass, remote, config_entry):
    """Dashboards keep the name, the unit and the device class through an outage."""
    remote.states["sensor.temp"] = {"state": "12", "attributes": {"friendly_name": "Temp", "unit_of_measurement": "°C"}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "sensor.garage_temp") == "12")

    remote.available = False
    await remote.drop()
    await wait_for(lambda: state_of(hass, "sensor.garage_temp") == STATE_UNAVAILABLE)
    assert hass.states.get("sensor.garage_temp").attributes["unit_of_measurement"] == "°C"
    assert connection_state(hass) in ("disconnected", "reconnecting")


async def test_an_outage_changes_each_relayed_entity_once(hass, remote, config_entry):
    """No removal then re-creation: automations triggered on any change would fire twice."""
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "on")
    changes = []
    hass.bus.async_listen(
        "state_changed",
        lambda event: changes.append(event.data["new_state"] and event.data["new_state"].state)
        if event.data["entity_id"] == "switch.garage_pump" else None,
    )

    remote.available = False
    await remote.drop()
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == STATE_UNAVAILABLE)
    remote.available = True
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "on")
    await hass.async_block_till_done()
    assert changes == [STATE_UNAVAILABLE, "on"]  # never None (removed)


async def test_remote_that_never_answers_at_startup_does_not_block_home_assistant(hass, remote, config_entry):
    """A remote that accepts the connection and stays silent (frozen, half-open 4G link)."""
    remote.discovery_hangs = True
    await setup_entry(hass, config_entry)
    async with asyncio.timeout(2):
        await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED


async def test_remote_that_never_answers_is_retried_and_connects_once_it_answers(hass, remote, config_entry, monkeypatch):
    """Each attempt gives up after DISCOVERY_TIMEOUT instead of aiohttp's 5 minutes (#389)."""
    monkeypatch.setattr(rest_api, "DISCOVERY_TIMEOUT", 0.2)
    remote.discovery_hangs = True
    await setup_entry(hass, config_entry)
    await wait_for(lambda: remote.discovery_count >= 2)
    assert connection_state(hass) != "connected"
    remote.discovery_hangs = False
    await wait_for(lambda: connection_state(hass) == "connected")


async def test_a_long_action_on_the_remote_is_not_reported_as_not_sent(hass, remote, config_entry, monkeypatch, caplog):
    """The remote answers a call when the action ends: a long script answers after the timeout."""
    monkeypatch.setattr(connection, "CALL_TIMEOUT", 0.2)
    remote.states["script.long"] = {"state": "off", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "script.garage_long") == "off")
    async_mock_service(hass, "script", "turn_on")
    remote.answer_calls = False

    await hass.services.async_call("script", "turn_on", {"entity_id": "script.garage_long"}, blocking=True)
    await wait_for(lambda: "may still be running" in caplog.text)
    assert "was not sent" not in caplog.text
    assert config_entry.runtime_data._unsent_logged is False  # the next real outage is still reported


async def test_a_refused_state_list_keeps_the_entities_and_retries(hass, remote, config_entry):
    remote.unknown_commands = {"subscribe_entities"}  # before 2024.9: the states come as a list
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "on")

    remote.refuse_states = True
    await remote.drop()
    await wait_for(lambda: remote.connection_count >= 3)  # reconnects instead of staying half set up
    assert state_of(hass, "switch.garage_pump") == STATE_UNAVAILABLE
    assert "switch.garage_pump" in config_entry.runtime_data._entities
    remote.refuse_states = False
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "on")


async def test_refused_token_of_a_yaml_remote_points_to_the_yaml(hass, remote, config_entry, caplog):
    """A reauth form would refuse to change a YAML entry: say where to fix it instead."""
    entry = MockConfigEntry(
        domain=config_entry.domain, unique_id=config_entry.unique_id, title="Garage (YAML)",
        source="import", data={**config_entry.data, "access_token": "revoked"}, options=config_entry.options,
    )
    await setup_entry(hass, entry)
    await wait_for(lambda: "fix it in configuration.yaml" in caplog.text)
    assert not hass.config_entries.flow.async_progress_by_handler("remote_homeassistant")


async def test_a_change_right_after_the_state_list_wins(hass, remote, config_entry, monkeypatch):
    """Before 2024.9: a state_changed that follows the list on the link is newer than the list."""
    remote.unknown_commands = {"subscribe_entities"}
    remote.states["switch.pump"] = {"state": "off", "attributes": {}}
    handle = remote._handle

    async def _handle(ws, msg):
        await handle(ws, msg)
        if msg["type"] == "get_states":
            await remote.set_state("switch.pump", "on")

    monkeypatch.setattr(remote, "_handle", _handle)
    await setup_entry(hass, config_entry)
    await wait_for(lambda: connection_state(hass) == "connected")
    await asyncio.sleep(0.2)
    assert state_of(hass, "switch.garage_pump") == "on"


async def test_a_remote_that_fails_after_the_login_is_one_outage(hass, remote, config_entry, caplog):
    """Logged once, no flip of the connection sensor nor of the entities at each attempt."""
    caplog.set_level(logging.INFO)
    remote.unknown_commands = {"subscribe_entities"}  # before 2024.9: the states come as a list
    remote.refuse_states = True
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: remote.connection_count >= 3)
    changes = []
    unsubscribe = hass.bus.async_listen("state_changed", lambda event: changes.append(event.data["entity_id"]))
    await wait_for(lambda: remote.connection_count >= 5)
    unsubscribe()
    assert not changes  # neither the connection sensor nor the entities
    assert "connected to" not in caplog.text
    assert len([r for r in caplog.records if r.levelno == logging.INFO and "lost" in r.getMessage()]) == 1

    remote.refuse_states = False
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "on" and connection_state(hass) == "connected")


async def test_an_entity_removed_on_the_remote_leaves_a_local_one_of_the_same_id(hass, remote, config_entry):
    """No prefix, and a filter keeps the remote's switch.pump out: the local switch.pump is not ours."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, options={"service_prefix": "garage_", "exclude_entities": ["switch.pump"]}
    )
    remote.unknown_commands = {"subscribe_entities"}  # every state_changed comes, filtered here
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    remote.states["switch.other"] = {"state": "on", "attributes": {}}
    hass.states.async_set("switch.pump", "local")
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "switch.other") == "on")

    await remote.remove_state("switch.pump")
    await remote.set_state("switch.other", "off")  # after the removal on the link
    await wait_for(lambda: state_of(hass, "switch.other") == "off")
    assert state_of(hass, "switch.pump") == "local"


async def test_a_threshold_filter_keeps_the_entity_when_the_list_is_read_again(hass, remote, config_entry):
    """A value out of the filter's range at a reconnection keeps the last state: the entity is not removed."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={
        **config_entry.options,
        "filter": [{"entity_id": "sensor.power", "unit_of_measurement": None, "above": 5000.0, "below": None}],
    })
    remote.states["sensor.power"] = {"state": "100", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "sensor.garage_power") == "100")

    remote.states["sensor.power"] = {"state": "9000", "attributes": {}}  # changed during the drop
    await remote.drop()
    await wait_for(lambda: remote.connection_count == 2)
    await wait_for(lambda: connection_state(hass) == "connected")
    assert state_of(hass, "sensor.garage_power") == "100"  # its value from before the outage
    await remote.set_state("sensor.power", "200")
    await wait_for(lambda: state_of(hass, "sensor.garage_power") == "200")


async def test_another_instance_at_the_address_is_a_warning_during_an_outage(hass, remote, config_entry, caplog):
    """The remote rebooted (outage logged), then another Home Assistant got its address: the user must act."""
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "on")
    remote.available = False
    await remote.drop()
    await wait_for(lambda: config_entry.runtime_data.event_counts["discovery_failed"] >= 1)

    remote.discovery_body = {"uuid": "f" * 32, "location_name": "Other", "ha_version": "2024.1.0"}
    remote.available = True
    await wait_for(lambda: config_entry.runtime_data.event_counts["wrong_instance"] >= 3)
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING and "another Home Assistant" in r.getMessage()]
    assert len(warnings) == 1


async def test_a_bug_before_the_states_are_asked_for_is_retried(hass, remote, config_entry, monkeypatch, caplog):
    """Nothing would come: the link must not look connected, it retries, and the bug is logged once."""
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    subscribe_entities, failures = connection.RemoteConnection._subscribe_entities, []

    async def _broken(self):
        if len(failures) < 3:
            failures.append(1)
            raise RuntimeError("boom")
        return await subscribe_entities(self)

    monkeypatch.setattr(connection.RemoteConnection, "_subscribe_entities", _broken)
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "on")
    assert remote.connection_count == 4
    assert len([r for r in caplog.records if r.levelno >= logging.ERROR and "boom" in r.getMessage()]) == 1


async def test_a_remote_that_does_not_list_its_actions_still_relays_its_states(hass, remote, config_entry, caplog):
    """Only the proxy actions need the list: no reconnection loop for them."""
    remote.unknown_commands = {"get_services"}
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "on" and connection_state(hass) == "connected")
    assert "does not list its actions" in caplog.text
    await asyncio.sleep(0.2)
    assert remote.connection_count == 1


async def test_a_local_entity_that_took_the_id_during_an_outage_keeps_its_state(hass, remote, config_entry):
    """#435: the state from before the outage is not written over a local entity, nor removed from it."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={
        **config_entry.options,
        "filter": [{"entity_id": "sensor.power", "unit_of_measurement": None, "above": 5000.0, "below": None}],
    })
    remote.states["sensor.power"] = {"state": "100", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "sensor.garage_power") == "100")

    remote.available = False
    await remote.drop()
    await wait_for(lambda: state_of(hass, "sensor.garage_power") == STATE_UNAVAILABLE)
    registry = er.async_get(hass)
    registry.async_remove("sensor.garage_power")
    hass.states.async_remove("sensor.garage_power")  # Home Assistant gives no entity an ID that has a state
    registry.async_get_or_create("sensor", "template", "local", suggested_object_id="garage_power")
    hass.states.async_set("sensor.garage_power", "7")
    remote.states["sensor.power"] = {"state": "9000", "attributes": {}}  # left out by the filter: the restore path
    remote.available = True

    await wait_for(lambda: connection_state(hass) == "connected")
    await hass.async_block_till_done()
    assert state_of(hass, "sensor.garage_power") == "7"


async def test_a_relayed_entity_renamed_in_the_registry_keeps_updating_after_a_drop(hass, remote, config_entry):
    """#435: from 4.9 its state is under the new ID, and stays there after a reconnect."""
    remote.states["sensor.power"] = {"state": "100", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "sensor.garage_power") == "100")
    er.async_get(hass).async_update_entity("sensor.garage_power", new_entity_id="sensor.my_power")

    await remote.drop()
    await wait_for(lambda: remote.connection_count == 2)
    await wait_for(lambda: connection_state(hass) == "connected")
    await remote.set_state("sensor.power", "200")
    await wait_for(lambda: state_of(hass, "sensor.my_power") == "200")
    assert hass.states.get("sensor.garage_power") is None


async def test_a_relayed_entity_whose_registry_entry_was_deleted_in_an_outage_is_removed(hass, remote, config_entry):
    """#435: gone from the remote after the drop, its unavailable state goes too, registry entry or not."""
    remote.states["sensor.power"] = {"state": "100", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "sensor.garage_power") == "100")

    remote.available = False
    await remote.drop()
    await wait_for(lambda: state_of(hass, "sensor.garage_power") == STATE_UNAVAILABLE)
    er.async_get(hass).async_remove("sensor.garage_power")
    del remote.states["sensor.power"]
    remote.available = True

    await wait_for(lambda: connection_state(hass) == "connected")
    await wait_for(lambda: hass.states.get("sensor.garage_power") is None)


async def test_an_entry_without_verify_ssl_checks_the_certificate(hass, config_entry):
    """The fallback matches the default of the YAML schema and the config flow."""
    data = {key: value for key, value in config_entry.data.items() if key != "verify_ssl"}
    entry = MockConfigEntry(domain=config_entry.domain, unique_id=config_entry.unique_id, data=data)
    assert connection.RemoteConnection(hass, entry)._verify_ssl is True


async def test_the_id_of_this_instance_is_read_before_the_link(hass, remote, config_entry):
    """Home Assistant 2024.12 never ends that first read once cancelled: a link cut during it would wait for good."""
    hass.data.pop("core.uuid", None)
    remote.available = False
    await setup_entry(hass, config_entry)
    assert isinstance(hass.data["core.uuid"], str)
