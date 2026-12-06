"""Connection lifecycle against a fake remote instance."""
from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest

from homeassistant.components import camera, persistent_notification
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

from custom_components.remote_homeassistant.const import DOMAIN

from .conftest import REMOTE_UUID, wait_for

MODULE = "custom_components.remote_homeassistant"


async def _setup(hass, config_entry):
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)


def _connection(hass, config_entry):
    return hass.data[DOMAIN][config_entry.entry_id]["remote_connection"]


async def test_relays_remote_states(hass, remote, config_entry):
    remote.states["switch.moteur"] = {"state": "on", "attributes": {}}
    await _setup(hass, config_entry)

    await wait_for(lambda: hass.states.get("switch.garage_moteur") is not None)
    assert hass.states.get("switch.garage_moteur").state == "on"

    await remote.set_state("switch.moteur", "off")
    await wait_for(lambda: hass.states.get("switch.garage_moteur").state == "off")


async def test_unreachable_remote_does_not_block_startup(hass, remote, config_entry):
    remote.available = False
    await _setup(hass, config_entry)

    async with asyncio.timeout(2):
        await hass.async_block_till_done()


async def test_bad_message_does_not_kill_the_link(hass, remote, config_entry):
    remote.states["switch.moteur"] = {"state": "on", "attributes": {}}
    await _setup(hass, config_entry)
    await wait_for(lambda: hass.states.get("switch.garage_moteur") is not None)

    await remote.push_event({})  # malformed: no entity_id
    await remote.set_state("switch.moteur", "off")

    await wait_for(lambda: hass.states.get("switch.garage_moteur").state == "off")


async def test_silent_link_is_closed_and_reopened(hass, remote, config_entry):
    remote.answer_pings = False
    with patch(f"{MODULE}.HEARTBEAT_INTERVAL", 0.2):
        await _setup(hass, config_entry)
        await wait_for(lambda: remote.connection_count >= 2)


async def test_reload_during_outage_keeps_a_single_connection(
    hass, remote, config_entry
):
    assert await async_setup_component(hass, "switch", {})
    remote.states["switch.moteur"] = {"state": "on", "attributes": {}}
    with patch(f"{MODULE}.RECONNECT_INTERVAL", 0.05, create=True):
        await _setup(hass, config_entry)
        await wait_for(lambda: remote.connection_count == 1)

        remote.available = False
        await remote.drop()
        await asyncio.sleep(0.1)
        await hass.config_entries.async_reload(config_entry.entry_id)
        await asyncio.sleep(0.1)
        remote.available = True

        await wait_for(lambda: hass.states.get("switch.garage_moteur") is not None)
        await asyncio.sleep(0.3)  # time for a leftover loop to connect too
        assert len(remote.connections) == 1

        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": "switch.garage_moteur"}, blocking=True
        )
        await wait_for(lambda: remote.service_calls)
        await asyncio.sleep(0.2)
        assert len(remote.service_calls) == 1
        assert remote.service_calls[0]["service_data"]["entity_id"] == ["switch.moteur"]


async def test_answered_calls_release_their_handler(hass, remote, config_entry):
    await _setup(hass, config_entry)
    await wait_for(lambda: remote.connection_count == 1)
    connection = _connection(hass, config_entry)
    await wait_for(lambda: connection._connection is not None)

    for _ in range(20):
        await connection.call(lambda message: None, "ping")

    await wait_for(lambda: not connection._handlers)


# aiohttp re-arms its ping timer when the server's close frame arrives after a
# client-side close(); the timer then fires once on the closed socket, harmlessly.
@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_unload_removes_relayed_states(hass, remote, config_entry):
    remote.states["switch.moteur"] = {"state": "on", "attributes": {}}
    await _setup(hass, config_entry)
    await wait_for(lambda: hass.states.get("switch.garage_moteur") is not None)

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await wait_for(lambda: not remote.connections)

    assert hass.states.get("switch.garage_moteur") is None


async def test_drop_keeps_entities_as_unavailable(hass, remote, config_entry):
    remote.states["binary_sensor.porte"] = {
        "state": "on",
        "attributes": {"friendly_name": "Porte"},
    }
    changes = []
    hass.bus.async_listen(
        "state_changed",
        lambda event: changes.append(event)
        if event.data["entity_id"] == "binary_sensor.garage_porte"
        else None,
    )
    with patch(f"{MODULE}.RECONNECT_INTERVAL", 0.05):
        await _setup(hass, config_entry)
        await wait_for(lambda: hass.states.get("binary_sensor.garage_porte") is not None)

        remote.available = False
        await remote.drop()
        await wait_for(
            lambda: hass.states.get("binary_sensor.garage_porte").state == "unavailable"
        )
        assert hass.states.get("binary_sensor.garage_porte").name == "Porte"

        remote.available = True
        await wait_for(lambda: hass.states.get("binary_sensor.garage_porte").state == "on")

    # Never removed and re-created: automations do not see a fresh "on"
    assert [e.data["new_state"].state for e in changes] == ["on", "unavailable", "on"]
    assert changes[1].data["old_state"] is not None


async def test_entity_gone_during_outage_is_removed_on_reconnect(
    hass, remote, config_entry
):
    remote.states["switch.moteur"] = {"state": "on", "attributes": {}}
    remote.states["switch.ancien"] = {"state": "off", "attributes": {}}
    with patch(f"{MODULE}.RECONNECT_INTERVAL", 0.05):
        await _setup(hass, config_entry)
        await wait_for(lambda: hass.states.get("switch.garage_ancien") is not None)

        remote.available = False
        await remote.drop()
        await wait_for(lambda: hass.states.get("switch.garage_ancien").state == "unavailable")
        del remote.states["switch.ancien"]
        remote.available = True

        await wait_for(lambda: hass.states.get("switch.garage_moteur").state == "on")
    assert hass.states.get("switch.garage_ancien") is None


async def test_entities_use_the_registry_entity_id(hass, remote, config_entry):
    assert await async_setup_component(hass, "switch", {})
    registry = er.async_get(hass)
    # A local entity already owns the id the prefix would give
    registry.async_get_or_create("switch", "demo", "local", suggested_object_id="garage_moteur")
    hass.states.async_set("switch.garage_moteur", "local")
    remote.states["switch.moteur"] = {"state": "on", "attributes": {}}

    await _setup(hass, config_entry)
    await wait_for(lambda: hass.states.get("switch.garage_moteur_2") is not None)

    assert hass.states.get("switch.garage_moteur").state == "local"
    relayed = registry.async_get("switch.garage_moteur_2")
    assert relayed.config_entry_id == config_entry.entry_id
    # Unchanged unique_id format: existing installs keep their entities
    assert relayed.unique_id == f"{REMOTE_UUID[:16]}_switch.garage_moteur"

    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": "switch.garage_moteur_2"}, blocking=True
    )
    await wait_for(lambda: remote.service_calls)
    assert remote.service_calls[0]["service_data"]["entity_id"] == ["switch.moteur"]


async def test_renamed_entity_keeps_working_under_its_new_id(hass, remote, config_entry):
    assert await async_setup_component(hass, "switch", {})
    remote.states["switch.moteur"] = {"state": "on", "attributes": {}}
    await _setup(hass, config_entry)
    await wait_for(lambda: hass.states.get("switch.garage_moteur") is not None)

    er.async_get(hass).async_update_entity(
        "switch.garage_moteur", new_entity_id="switch.moteur_box_54"
    )
    await hass.async_block_till_done()
    assert hass.states.get("switch.garage_moteur") is None
    assert hass.states.get("switch.moteur_box_54").state == "on"

    await remote.set_state("switch.moteur", "off")
    await wait_for(lambda: hass.states.get("switch.moteur_box_54").state == "off")
    assert hass.states.get("switch.garage_moteur") is None

    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": "switch.moteur_box_54"}, blocking=True
    )
    await wait_for(lambda: remote.service_calls)
    assert remote.service_calls[0]["service_data"]["entity_id"] == ["switch.moteur"]


async def test_refused_command_is_reported(hass, remote, config_entry, caplog):
    assert await async_setup_component(hass, "switch", {})
    remote.states["switch.moteur"] = {"state": "on", "attributes": {}}
    remote.refuse_calls = "Update already in progress"
    await _setup(hass, config_entry)
    await wait_for(lambda: hass.states.get("switch.garage_moteur") is not None)

    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.garage_moteur"}, blocking=True
    )
    await wait_for(lambda: "Garage refused" in caplog.text)
    assert (
        "Garage refused switch.turn_off on switch.moteur: Update already in progress"
        in caplog.text
    )
    notifications = persistent_notification._async_get_or_create_notifications(hass)
    assert any(
        "Update already in progress" in n["message"] for n in notifications.values()
    )
    assert not _connection(hass, config_entry)._handlers


async def test_remote_camera_is_served_locally(hass, remote, config_entry):
    remote.states["camera.porte"] = {
        "state": "idle",
        "attributes": {
            "friendly_name": "Porte",
            "access_token": "remote-secret",
            "entity_picture": "/api/camera_proxy/camera.porte?token=remote-secret",
        },
    }
    await _setup(hass, config_entry)
    await wait_for(lambda: hass.states.get("camera.garage_porte") is not None)

    state = hass.states.get("camera.garage_porte")
    assert state.state == "idle"
    assert state.attributes["friendly_name"] == "Porte"
    # a local camera: the local token and proxy, not the remote ones
    assert "remote-secret" not in str(state.attributes)
    image = await camera.async_get_image(hass, "camera.garage_porte")
    assert image.content == b"jpeg of camera.porte"

    await remote.set_state("camera.porte", "unavailable")
    await wait_for(lambda: hass.states.get("camera.garage_porte").state == "unavailable")


async def test_remote_repairs_are_mirrored_and_fixed(
    hass, hass_client, remote, config_entry
):
    assert await async_setup_component(hass, "repairs", {})
    remote.issues = [
        {
            "domain": "marketplace",
            "issue_domain": None,
            "issue_id": "restart_required",
            "ignored": False,
            "is_fixable": True,
            "learn_more_url": None,
            "severity": "warning",
            "translation_key": "restart_required",
            "translation_placeholders": {"name": "SLZB-06"},
        }
    ]
    remote.translations = {
        "component.marketplace.issues.restart_required.title": "Restart required for {name}"
    }
    await _setup(hass, config_entry)
    issue_id = f"{config_entry.entry_id}_marketplace_restart_required"
    registry = ir.async_get(hass)
    await wait_for(lambda: registry.async_get_issue(DOMAIN, issue_id) is not None)
    issue = registry.async_get_issue(DOMAIN, issue_id)
    assert issue.translation_placeholders["remote"] == "Garage"
    assert issue.translation_placeholders["title"] == "Restart required for SLZB-06"
    assert issue.is_fixable

    client = await hass_client()
    response = await client.post(
        "/api/repairs/issues/fix", json={"handler": DOMAIN, "issue_id": issue_id}
    )
    flow = await response.json()
    assert flow["step_id"] == "confirm"
    response = await client.post(f"/api/repairs/issues/fix/{flow['flow_id']}", json={})
    assert (await response.json())["type"] == "create_entry"
    assert remote.fixed == ["restart_required"]
    # the remote dropped it: gone here too
    await wait_for(lambda: registry.async_get_issue(DOMAIN, issue_id) is None)
