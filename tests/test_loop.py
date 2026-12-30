"""Two instances that relay each other (#294): what comes back from the remote is not imported again."""
from __future__ import annotations

import asyncio

import pytest
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.instance_id import async_get as async_get_instance_id

from custom_components.remote_homeassistant.const import DOMAIN

from .conftest import connection_state, setup_entry, state_of, wait_for

GET_ENTRIES = "config/entity_registry/get_entries"
# What a remote of 2024.8 and earlier does not have: it sends every state_changed
OLD_REMOTE = {"subscribe_entities"}


@pytest.fixture(params=["filtered by the remote", "every state"])
def any_remote(request, remote):
    if request.param == "every state":
        remote.unknown_commands |= OLD_REMOTE
    return remote


async def _relayed_from_here(hass, entity_id):
    """The unique ID the remote gave an entity it got from this instance: the same in every 4.x."""
    return f"{(await async_get_instance_id(hass))[:16]}_{entity_id}"


def _relayed(hass):
    """Remote entity IDs registered here, without the prefix; the link's own sensors aside."""
    return {
        entry.entity_id.replace("garage_", "", 1) for entry in er.async_get(hass).entities.values()
        if entry.platform == DOMAIN and entry.translation_key not in ("connection", "data_received")
    }


async def test_own_entities_do_not_come_back(hass, any_remote, config_entry):
    remote = any_remote
    unique_id = await _relayed_from_here(hass, "switch.home_gate")
    remote.states["switch.home_gate"] = {"state": "on", "attributes": {"unique_id": unique_id}}
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: connection_state(hass) == "connected")

    # changed, and added while the link is up
    await remote.set_state("switch.home_gate", "off", unique_id=unique_id)
    await remote.set_state("light.home_new", "on", unique_id=await _relayed_from_here(hass, "light.home_new"))
    await remote.set_state("switch.pump", "off")
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "off")
    assert _relayed(hass) == {"switch.pump"}
    assert state_of(hass, "switch.garage_home_gate") is None

    await remote.drop()
    await wait_for(lambda: remote.connection_count == 2 and connection_state(hass) == "connected")
    assert _relayed(hass) == {"switch.pump"}
    assert set(remote.asked_about) == {"switch.pump"}  # their states said it all


async def test_a_chain_keeps_working(hass, any_remote, config_entry):
    """A third instance relayed by the remote carries that instance's ID, not ours."""
    remote = any_remote
    chained = "fedcba9876543210_"
    remote.states["switch.cellar_fan"] = {"state": "on", "attributes": {"unique_id": f"{chained}switch.cellar_fan"}}
    remote.states["camera.cellar"] = {"state": "idle", "attributes": {}}
    remote.registry_unique_ids["camera.cellar"] = f"{chained}camera.cellar"
    remote.states["light.other"] = {"state": "on", "attributes": {"unique_id": 5}}  # another integration's attribute
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "camera.garage_cellar") == "idle")
    assert _relayed(hass) == {"switch.cellar_fan", "camera.cellar", "light.other"}


async def test_own_cameras_do_not_come_back(hass, any_remote, config_entry):
    """From 4.7 a relayed camera is a camera entity, whose state does not say where it comes from."""
    remote = any_remote
    remote.states["camera.home_door"] = {"state": "idle", "attributes": {}}
    remote.states["camera.porch"] = {"state": "idle", "attributes": {}}
    remote.registry_unique_ids["camera.home_door"] = await _relayed_from_here(hass, "camera.home_door")
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "camera.garage_porch") == "idle")
    assert remote.received[GET_ENTRIES] == 1  # one question for all of them

    await remote.set_state("camera.home_door", "recording")
    await remote.set_state("camera.porch", "recording")
    await wait_for(lambda: state_of(hass, "camera.garage_porch") == "recording")
    assert _relayed(hass) == {"camera.porch"}
    assert remote.received[GET_ENTRIES] == 1

    remote.registry_unique_ids["camera.home_new"] = await _relayed_from_here(hass, "camera.home_new")
    await remote.set_state("camera.home_new", "idle")
    await remote.set_state("camera.yard", "idle")
    await wait_for(lambda: state_of(hass, "camera.garage_yard") == "idle")
    assert _relayed(hass) == {"camera.porch", "camera.yard"}


async def test_restored_states_do_not_come_back(hass, any_remote, config_entry):
    """At its start the remote writes its registry entries as unavailable, without their other attributes."""
    remote = any_remote
    restored = {"restored": True, "friendly_name": "Gate"}
    remote.states["switch.home_gate"] = {"state": "unavailable", "attributes": restored}
    remote.states["switch.pump"] = {"state": "unavailable", "attributes": restored}
    remote.registry_unique_ids["switch.home_gate"] = await _relayed_from_here(hass, "switch.home_gate")
    remote.registry_unique_ids["switch.pump"] = "zigbee-pump"
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "unavailable")
    assert _relayed(hass) == {"switch.pump"}

    # The remote's own link is back
    await remote.set_state("switch.home_gate", "on", unique_id=remote.registry_unique_ids["switch.home_gate"])
    await remote.set_state("switch.pump", "on")
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "on")
    assert _relayed(hass) == {"switch.pump"}

    # It restarts: what is relayed already is not asked about again
    asked = remote.received[GET_ENTRIES]
    await remote.set_state("switch.pump", "unavailable", **restored)
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "unavailable")
    assert remote.received[GET_ENTRIES] == asked


async def test_removed_while_its_origin_is_asked(hass, remote, config_entry):
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    remote.silent_commands.add(GET_ENTRIES)
    remote.states["camera.porch"] = {"state": "idle", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: remote.received[GET_ENTRIES] == 1)
    await remote.remove_state("camera.porch")
    await remote.set_state("switch.pump", "off")
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "off")
    await remote.drop()  # the question is asked again on the next connection, for what is left
    await wait_for(lambda: remote.connection_count == 2 and connection_state(hass) == "connected")
    assert remote.asked_about == ["camera.porch", "switch.pump", "switch.pump"]  # not the camera again
    assert _relayed(hass) == {"switch.pump"}


@pytest.mark.parametrize("answer", ["refused", "silent"])
async def test_a_remote_that_cannot_tell_keeps_its_cameras(hass, remote, config_entry, monkeypatch, answer):
    """A Home Assistant without that command, or no answer: relayed as before."""
    from custom_components.remote_homeassistant import connection

    monkeypatch.setattr(connection, "LIST_TIMEOUT", 0.3)
    (remote.unknown_commands if answer == "refused" else remote.silent_commands).add(GET_ENTRIES)
    remote.states["camera.porch"] = {"state": "idle", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "camera.garage_porch") == "idle")
    assert remote.connection_count == 1


async def test_excluded_cameras_are_not_asked_about(hass, remote, config_entry):
    remote.unknown_commands |= OLD_REMOTE
    remote.states["camera.porch"] = {"state": "idle", "attributes": {}}
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, "exclude_domains": ["camera"]})
    await setup_entry(hass, config_entry)
    await wait_for(lambda: connection_state(hass) == "connected" and state_of(hass, "switch.garage_pump") == "on")
    await wait_for(lambda: remote.asked_about)
    assert set(remote.asked_about) == {"switch.pump"}


async def test_copies_registered_before_are_left_alone(hass, remote, config_entry):
    """No state for them any more; removing them from the registry is for the user, or a later version."""
    registry = er.async_get(hass)
    copy = registry.async_get_or_create(
        "switch", DOMAIN, "0123456789abcdef_switch.garage_home_gate", suggested_object_id="garage_home_gate")
    remote.states["switch.home_gate"] = {
        "state": "on", "attributes": {"unique_id": await _relayed_from_here(hass, "switch.home_gate")}}
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "on")
    kept = registry.async_get("switch.garage_home_gate")
    assert (kept.id, kept.unique_id, kept.config_entry_id) == (copy.id, copy.unique_id, None)
    assert state_of(hass, "switch.garage_home_gate") is None


async def test_without_prefixes_an_old_remote_does_not_make_entities_flap(hass, remote, config_entry):
    """Before 4.8, a remote with no prefix writes its own entity again as relayed from here: keep relaying it."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, "entity_prefix": ""})
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "switch.pump") == "on")
    await remote.set_state("switch.pump", "on", unique_id=await _relayed_from_here(hass, "switch.pump"))
    await remote.set_state("switch.pump", "off")
    await wait_for(lambda: state_of(hass, "switch.pump") == "off")


async def test_thousands_of_old_copies_are_asked_about_in_parts(hass, remote, config_entry):
    """#320: a loop left 72,000 of them; one answer for all would not fit in a message."""
    restored = {"restored": True}
    for i in range(1200):
        remote.states[f"sensor.home_{i}"] = {"state": "unavailable", "attributes": restored}
        remote.registry_unique_ids[f"sensor.home_{i}"] = await _relayed_from_here(hass, f"sensor.home_{i}")
    remote.states["sensor.temp"] = {"state": "unavailable", "attributes": restored}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "sensor.garage_temp") == "unavailable")
    assert _relayed(hass) == {"sensor.temp"}
    assert remote.received[GET_ENTRIES] == 3


async def _hold_the_question(remote):
    """The commands that ask for origins, kept without an answer."""
    questions, handle = [], remote._handle

    async def keep(ws, msg):
        if msg["type"] == GET_ENTRIES:
            questions.append(msg)
        else:
            await handle(ws, msg)

    remote._handle = keep
    return questions


async def test_the_answer_is_about_the_camera_of_that_time(hass, remote, config_entry):
    """Replaced by another camera of the same ID right after the answer: the new one is asked about."""
    remote.unknown_commands |= OLD_REMOTE
    remote.states["camera.door"] = {"state": "idle", "attributes": {}}
    questions = await _hold_the_question(remote)
    await setup_entry(hass, config_entry)
    await wait_for(lambda: questions)
    own = await _relayed_from_here(hass, "camera.door")
    await asyncio.gather(
        remote.send_raw({"id": questions[0]["id"], "type": "result", "success": True,
                         "result": {"camera.door": {"unique_id": own}}}),
        remote.remove_state("camera.door"),
        remote.set_state("camera.door", "recording"),
    )
    await wait_for(lambda: len(questions) == 2)
    await remote.send_raw({"id": questions[1]["id"], "type": "result", "success": True,
                           "result": {"camera.door": {"unique_id": "native"}}})
    await wait_for(lambda: state_of(hass, "camera.garage_door") == "recording")


async def test_each_part_is_relayed_as_soon_as_it_is_answered(hass, remote, config_entry, monkeypatch):
    from custom_components.remote_homeassistant import connection

    monkeypatch.setattr(connection, "ORIGINS_PER_CALL", 1)
    remote.states["camera.a"] = remote.states["camera.b"] = {"state": "idle", "attributes": {}}
    questions = await _hold_the_question(remote)
    await setup_entry(hass, config_entry)
    await wait_for(lambda: questions)
    await remote.send_raw({"id": questions[0]["id"], "type": "result", "success": True, "result": {"camera.a": None}})
    await wait_for(lambda: state_of(hass, "camera.garage_a") == "idle")
    assert state_of(hass, "camera.garage_b") is None
    await wait_for(lambda: len(questions) == 2)
    assert [question["entity_ids"] for question in questions] == [["camera.a"], ["camera.b"]]
