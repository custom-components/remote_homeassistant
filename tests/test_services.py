"""Commands sent from the main instance to the remote one."""
from __future__ import annotations

import asyncio

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component

try:
    from pytest_homeassistant.common import async_mock_service
except ImportError:
    from pytest_homeassistant_custom_component.common import async_mock_service

from .conftest import setup_entry, state_of, wait_for


async def _connected(hass, remote, config_entry, **options):
    remote.states["light.desk"] = {"state": "off", "attributes": {}}
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, **options})
    await setup_entry(hass, config_entry)
    await wait_for(lambda: hass.states.get("light.garage_desk") is not None)


async def test_call_on_a_relayed_entity_goes_to_the_remote(hass, remote, config_entry):
    await _connected(hass, remote, config_entry)
    local = async_mock_service(hass, "light", "turn_on")

    await hass.services.async_call(
        "light", "turn_on", {"entity_id": ["light.garage_desk", "light.kitchen"], "brightness": 80}, blocking=True
    )
    await wait_for(lambda: remote.service_calls)

    call = remote.service_calls[0]
    assert (call["domain"], call["service"]) == ("light", "turn_on")
    assert call["service_data"] == {"entity_id": ["light.desk"], "brightness": 80}
    assert len(local) == 1  # the local service still runs for the local entity


@pytest.mark.parametrize("target, sent", [
    ("light.garage_desk", [("light", ["light.desk"])]),
    ("group.garage_all", [("light", ["light.desk"])]),  # Home Assistant calls its members
    ("group.garage_house", [("light", ["light.desk"])]),  # a group in a group
    ("group.garage_partly", [("homeassistant", ["light.hidden"]), ("light", ["light.desk"])]),  # one is not relayed
    ("vacuum.garage_robot", [("homeassistant", ["vacuum.robot"])]),  # no such action here
])
async def test_homeassistant_toggle_reaches_the_remote_once(hass, remote, config_entry, target, sent):
    """Forwarded as homeassistant.toggle and as light.toggle, the second one undid the first."""
    await async_setup_component(hass, "homeassistant", {})
    remote.states["vacuum.robot"] = {"state": "docked", "attributes": {}}
    remote.states["group.all"] = {"state": "on", "attributes": {"entity_id": ["light.desk"]}}
    remote.states["group.house"] = {"state": "on", "attributes": {"entity_id": ["group.all", "group.house"]}}
    remote.states["group.partly"] = {"state": "on", "attributes": {"entity_id": ["light.desk", "light.hidden"]}}
    await _connected(hass, remote, config_entry)
    async_mock_service(hass, "light", "toggle")
    await hass.services.async_call("homeassistant", "toggle", {"entity_id": target}, blocking=True)
    await wait_for(lambda: remote.service_calls)
    await remote.set_state("light.desk", "unknown")  # round trip: earlier messages are handled
    await wait_for(lambda: state_of(hass, "light.garage_desk") == "unknown")
    calls = [(call["domain"], call["service_data"]["entity_id"]) for call in remote.service_calls]
    assert sorted(calls) == sent


async def test_call_on_local_entities_stays_local(hass, remote, config_entry):
    await _connected(hass, remote, config_entry)
    async_mock_service(hass, "light", "turn_on")

    await hass.services.async_call("light", "turn_on", {"entity_id": "light.kitchen"}, blocking=True)
    await hass.services.async_call("light", "turn_on", {}, blocking=True)
    await remote.set_state("light.desk", "on")  # round trip: earlier messages are handled
    await wait_for(lambda: hass.states.get("light.garage_desk").state == "on")
    assert remote.service_calls == []


async def test_proxy_service_runs_on_the_remote(hass, remote, config_entry):
    remote.services = {"script": {"restart_pump": {"name": "Restart pump", "fields": {}}}}
    await _connected(hass, remote, config_entry, services=["script.restart_pump"])
    await wait_for(lambda: hass.services.has_service("script", "garage_restart_pump"))

    await hass.services.async_call("script", "garage_restart_pump", {"delay": 5}, blocking=True)
    call = remote.service_calls[0]
    assert (call["domain"], call["service"], call["service_data"]) == ("script", "restart_pump", {"delay": 5})

    remote.refuse_calls = "Script is already running"
    with pytest.raises(HomeAssistantError, match="already running") as refusal:
        await hass.services.async_call("script", "garage_restart_pump", {}, blocking=True)
    assert refusal.value.translation_key == "action_refused"
    assert refusal.value.translation_placeholders == {"remote": "Garage", "error": "Script is already running"}

    remote.refuse_calls = ""  # an exception without a text on the remote: its code says more than nothing
    with pytest.raises(HomeAssistantError, match="home_assistant_error"):
        await hass.services.async_call("script", "garage_restart_pump", {}, blocking=True)

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    assert not hass.services.has_service("script", "garage_restart_pump")


@pytest.mark.parametrize("typed", ["restart_pump", " script.restart_pump", ".restart_pump", "script.", "Script.Restart"])
async def test_a_service_typed_wrong_is_skipped(hass, remote, config_entry, caplog, typed):
    remote.services = {"script": {"open_gate": {}}}
    await _connected(hass, remote, config_entry, services=[typed, "script.open_gate"], load_components=["sensor.template"])
    await wait_for(lambda: hass.services.has_service("script", "garage_open_gate"))

    # Named by its code, not by its title: users paste their logs in public issues.
    assert f"{config_entry.runtime_data.log_name}: ignoring the service {typed!r}" in caplog.text
    assert "ignoring the component 'sensor.template', expected a domain" in caplog.text
    assert [service for service in hass.services.async_services() if service.strip() != service or not service] == []
    await remote.set_state("light.desk", "on")
    await wait_for(lambda: hass.states.get("light.garage_desk").state == "on")


async def test_refusal_of_the_remote_is_logged(hass, remote, config_entry, caplog):
    """A lock that refuses to lock at the remote must leave a trace on the main instance."""
    await _connected(hass, remote, config_entry)
    async_mock_service(hass, "light", "turn_on")
    remote.refuse_calls = "Bulb unreachable"

    await hass.services.async_call("light", "turn_on", {"entity_id": "light.garage_desk"}, blocking=True)
    await wait_for(lambda: "refused light.turn_on for light.desk: Bulb unreachable" in caplog.text)


async def test_call_during_an_outage_is_logged_once_and_never_sent_later(hass, remote, config_entry, caplog):
    await _connected(hass, remote, config_entry)
    async_mock_service(hass, "light", "turn_on")
    remote.available = False
    await remote.drop()
    await wait_for(lambda: hass.states.get("light.garage_desk").state == "unavailable")

    for _ in range(3):
        await hass.services.async_call("light", "turn_on", {"entity_id": "light.garage_desk"}, blocking=True)
    await wait_for(lambda: "light.turn_on for light.desk was not sent" in caplog.text)
    await hass.async_block_till_done()
    warned = [r for r in caplog.records if r.levelname == "WARNING" and "was not sent" in r.getMessage()]
    assert len(warned) == 1
    remote.available = True
    await wait_for(lambda: hass.states.get("light.garage_desk").state == "off")
    await asyncio.sleep(0.1)
    assert remote.service_calls == []


async def test_proxy_service_during_an_outage_fails_at_once(hass, remote, config_entry):
    remote.services = {"script": {"restart_pump": {"name": "Restart pump", "fields": {}}}}
    await _connected(hass, remote, config_entry, services=["script.restart_pump"])
    await wait_for(lambda: hass.services.has_service("script", "garage_restart_pump"))
    remote.available = False
    await remote.drop()
    await wait_for(lambda: hass.states.get("light.garage_desk").state == "unavailable")

    async with asyncio.timeout(2):  # not after SERVICE_CALL_LIMIT
        with pytest.raises(HomeAssistantError, match="not connected") as error:
            await hass.services.async_call("script", "garage_restart_pump", {}, blocking=True)
    assert error.value.translation_key == "not_connected"


async def test_a_link_cut_after_an_action_left_does_not_say_it_was_not_sent(hass, remote, config_entry):
    remote.services = {"script": {"restart_pump": {"name": "Restart pump", "fields": {}}}}
    await _connected(hass, remote, config_entry, services=["script.restart_pump"])
    await wait_for(lambda: hass.services.has_service("script", "garage_restart_pump"))
    remote.answer_calls = False
    action = hass.async_create_task(hass.services.async_call("script", "garage_restart_pump", {}, blocking=True))
    await wait_for(lambda: remote.service_calls)
    await remote.drop()
    with pytest.raises(HomeAssistantError) as error:
        await action
    assert error.value.translation_key == "no_answer"


async def test_only_the_entities_of_an_action_reach_the_remote(hass, remote, config_entry):
    """An area of this instance can have the ID of another one on the remote."""
    await _connected(hass, remote, config_entry)
    async_mock_service(hass, "light", "turn_off")
    target = {"entity_id": "light.garage_desk", "area_id": ["salon"], "device_id": "d", "label_id": "l", "floor_id": "f"}

    await hass.services.async_call("light", "turn_off", {"transition": 2}, target=target, blocking=True)
    await wait_for(lambda: remote.service_calls)

    assert remote.service_calls[0]["service_data"] == {"entity_id": ["light.desk"], "transition": 2}


async def test_purging_the_local_history_leaves_the_remote_one(hass, remote, config_entry):
    await _connected(hass, remote, config_entry)
    async_mock_service(hass, "recorder", "purge_entities")
    async_mock_service(hass, "light", "turn_on")

    await hass.services.async_call(
        "recorder", "purge_entities", {"entity_id": ["light.garage_desk"], "domains": ["sensor"]}, blocking=True
    )
    await hass.services.async_call("light", "turn_on", {"entity_id": "light.garage_desk"}, blocking=True)
    await wait_for(lambda: remote.service_calls)

    assert [call["domain"] for call in remote.service_calls] == ["light"]
