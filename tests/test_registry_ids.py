"""Which entity ID a relayed entity has, at the update to 4.9 and after: no settings, history or ID in use is lost.

Registries from before 4.9 are made here by `_as_4_8`; test_upgrades.py has some that past releases really wrote.
"""
from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import CoreState, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.entity_values import EntityValues
from homeassistant.setup import async_setup_component

from custom_components.remote_homeassistant import connection as link_module
from custom_components.remote_homeassistant import DATA_CUSTOMIZE, registry_ids
from custom_components.remote_homeassistant.const import DOMAIN

from .conftest import (
    REMOTE_UUID, TOKEN, FakeRemote, MockConfigEntry, connection_state, setup_entry, state_of, wait_for)

OTHER_UUID = "fedcba9876543210fedcba9876543210"
ON = {"state": "on", "attributes": {}}


@pytest.fixture
async def other(hass, remote):
    """A second remote, without a prefix, and its config entry."""
    fake = FakeRemote()
    fake.uuid = OTHER_UUID
    await fake.server.start_server()
    fake.entry = MockConfigEntry(
        domain=DOMAIN, unique_id=OTHER_UUID, title="Workshop", options={},
        data={"host": "127.0.0.1", "port": fake.server.port, "access_token": TOKEN, "secure": False, "verify_ssl": False})
    yield fake
    if hass.config_entries.async_get_entry(fake.entry.entry_id):
        await hass.config_entries.async_unload(fake.entry.entry_id)
    fake.available = False
    await fake.drop()
    await fake.server.close()  # the fixture of the first remote waits for the timers


def _as_4_8(hass, prefix, *sources, uuid=REMOTE_UUID):
    """The registry entries 4.8 and before make for these entities of a remote."""
    entries = []
    for source in sources:
        domain, object_id = source.split(".")
        entries.append(er.async_get(hass).async_get_or_create(
            domain, DOMAIN, f"{uuid[:16]}_{domain}.{prefix}{object_id}", suggested_object_id=f"{prefix}{object_id}"))
    return entries


def _named(hass, entity_id, name):
    er.async_get(hass).async_update_entity(entity_id, name=name)


def _name(hass, entity_id):
    entry = er.async_get(hass).async_get(entity_id)
    return entry and entry.name


def _has(remote, **sources):
    """The entities of the remote: domain_name="id of its registry entry there", None without one."""
    remote.states = {
        source.replace("__", "."): {"state": "idle" if source.startswith("camera") else "on", "attributes": {}}
        for source in sources
    }
    remote.registry_ids = {source.replace("__", "."): source_id for source, source_id in sources.items() if source_id}


async def _start(hass, entry, remote, *entity_ids, prefix=None, exclude=()):
    """Set the entry up, or reload it with another prefix, and wait for these states."""
    if hass.config_entries.async_get_entry(entry.entry_id) is None:
        entry.add_to_hass(hass)
    count = remote.connection_count
    if entry.state is ConfigEntryState.LOADED:
        await hass.config_entries.async_unload(entry.entry_id)
    options = {**entry.options, "exclude_entities": list(exclude)}
    if prefix is not None:
        options["entity_prefix"] = prefix
    hass.config_entries.async_update_entry(entry, options=options)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await wait_for(lambda: remote.connection_count > count and _states(hass) >= set(entity_ids))
    await _settled(hass, entry)
    assert _states(hass) >= set(entity_ids)


async def _settled(hass, entry):
    """The questions to the remote's registry are answered."""
    link = entry.runtime_data
    await wait_for(lambda: link._states_subscribed and link._names_known and (link._origin_task is None or link._origin_task.done()))
    await hass.async_block_till_done()


def _states(hass):
    """The relayed IDs that have a state."""
    return {
        state.entity_id for state in hass.states.async_all()
        if state.state in ("on", "idle") and not state.entity_id.endswith("_connectivity")
    }


def _issue(hass, entry, kind):
    return ir.async_get(hass).async_get_issue(DOMAIN, f"{entry.entry_id}_{kind}")


# At the update


async def test_a_dead_2_line_takes_the_id_in_use(hass, remote, config_entry):
    """The user tidied the unavailable line away, and set the entity in use for the voice assistants."""
    from homeassistant.components.homeassistant import exposed_entities

    assert await async_setup_component(hass, "homeassistant", {})
    registry = er.async_get(hass)
    registry.async_get_or_create("switch", "demo", "x", suggested_object_id="garage_pump")
    _as_4_8(hass, "garage_", "switch.pump")
    registry.async_remove("switch.garage_pump")
    registry.async_update_entity("switch.garage_pump_2", name="Pool", hidden_by=er.RegistryEntryHider.USER,
                                 disabled_by=er.RegistryEntryDisabler.USER)
    exposed_entities.async_expose_entity(hass, "conversation", "switch.garage_pump", False)

    _has(remote, switch__pump="r1")
    await _start(hass, config_entry, remote, "switch.garage_pump")
    entry = registry.async_get("switch.garage_pump")
    assert (entry.name, entry.hidden_by, entry.disabled_by) == ("Pool", None, None)
    assert entry.config_entry_id == config_entry.entry_id
    assert entry.options["conversation"]["should_expose"] is False
    assert registry.async_get("switch.garage_pump_2") is None
    assert not [issue for issue in ir.async_get(hass).issues.values() if issue.domain == DOMAIN]  # nothing changed


async def test_a_rename_that_had_no_effect_is_told(hass, remote, config_entry, caplog):
    """#363: the ID in use stays, automations have it."""
    _as_4_8(hass, "garage_", "switch.pump")
    er.async_get(hass).async_update_entity("switch.garage_pump", new_entity_id="switch.pool_pump")
    _has(remote, switch__pump="r1")
    await _start(hass, config_entry, remote, "switch.garage_pump")
    assert hass.states.get("switch.pool_pump") is None
    issue = _issue(hass, config_entry, "renames_reset")
    assert issue.translation_placeholders == {"remote": "Garage", "entities": "- `switch.garage_pump` (`switch.pool_pump`)"}
    assert issue.is_persistent and "`switch.pool_pump`" in caplog.text

    # Ignored: not told again at the next start, but another one is
    ir.async_ignore_issue(hass, DOMAIN, issue.issue_id, True)
    await _start(hass, config_entry, remote, "switch.garage_pump")
    assert _issue(hass, config_entry, "renames_reset").dismissed_version
    await hass.config_entries.async_unload(config_entry.entry_id)
    _as_4_8(hass, "garage_", "switch.lamp")
    er.async_get(hass).async_update_entity("switch.garage_lamp", new_entity_id="switch.my_lamp")
    _has(remote, switch__pump="r1", switch__lamp="r2")
    await _start(hass, config_entry, remote, "switch.garage_pump", "switch.garage_lamp")
    assert _issue(hass, config_entry, "renames_reset").dismissed_version is None


async def test_the_entry_with_the_id_in_use_keeps_its_settings(hass, remote, config_entry):
    """Imported once without the prefix, or a remote reinstalled: a dead line has the ID in use, and what the user set."""
    registry = er.async_get(hass)
    (dead,) = _as_4_8(hass, "garage_", "switch.pump", uuid=OTHER_UUID)
    (entry,) = _as_4_8(hass, "garage_", "switch.pump")
    assert entry.entity_id == "switch.garage_pump_2"
    _named(hass, "switch.garage_pump", "Pool")
    _has(remote, switch__pump="r1")
    await _start(hass, config_entry, remote, "switch.garage_pump")
    used, left = registry.async_get("switch.garage_pump"), registry.async_get("switch.garage_pump_2")
    assert (used.id, used.name, used.unique_id) == (dead.id, "Pool", entry.unique_id)
    assert (left.id, left.unique_id, left.config_entry_id) == (entry.id, dead.unique_id, None)
    assert hass.states.get("switch.garage_pump_2") is None


async def test_a_camera_of_4_6(hass, remote, config_entry):
    """4.6 wrote its state although it was disabled here."""
    _as_4_8(hass, "Garage_", "camera.porch")
    er.async_get(hass).async_update_entity("camera.garage_porch", disabled_by=er.RegistryEntryDisabler.USER)
    _has(remote, camera__porch="c1")
    await _start(hass, config_entry, remote, "camera.garage_porch", prefix="Garage_")


async def test_a_camera_of_4_8_that_got_a_2_follows_the_prefix(hass, remote, config_entry):
    """Home Assistant chose that ID, not the user."""
    registry = er.async_get(hass)
    registry.async_get_or_create("camera", "demo", "x", suggested_object_id="garage_porch")
    (porch,) = _as_4_8(hass, "garage_", "camera.porch")
    config_entry.add_to_hass(hass)
    registry.async_update_entity(porch.entity_id, config_entry_id=config_entry.entry_id)
    _has(remote, camera__porch="c1")
    await _start(hass, config_entry, remote, "camera.garage_porch_2")
    await _start(hass, config_entry, remote, "camera.cellar_porch", prefix="cellar_")


@pytest.mark.parametrize("holder", ["alive", "unknown", "gone"])
@pytest.mark.parametrize("backwards", [False, True])
async def test_same_id_on_two_remotes_and_a_real_2(hass, remote, config_entry, other, holder, backwards):
    """The other remote has `temp` and `temp_2`: whatever the order, `temp_2` stays the real one."""
    _as_4_8(hass, "", "sensor.temp")
    _as_4_8(hass, "", "sensor.temp", "sensor.temp_2", uuid=OTHER_UUID)
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={
        "service_prefix": "garage_", "entity_prefix": "late_" if holder == "gone" else ""})
    _has(remote, sensor__temp="a")
    remote.available = holder != "unknown"  # Home Assistant sets both entries up
    if remote.available:
        await _start(hass, config_entry, remote, "sensor.late_temp" if holder == "gone" else "sensor.temp")
    _has(other, sensor__temp="1", sensor__temp_2="2")
    if backwards:
        other.states = dict(reversed(other.states.items()))
    temp = "sensor.temp_3" if holder == "alive" else "sensor.temp"
    await _start(hass, other.entry, other, temp, "sensor.temp_2")
    for source, entity_id in (("sensor.temp", temp), ("sensor.temp_2", "sensor.temp_2")):
        assert other.entry.runtime_data.ids.source_at(entity_id) == source
    issue = _issue(hass, other.entry, "ids_changed")
    if holder == "alive":
        assert issue.translation_placeholders["entities"] == "- `sensor.temp` → `sensor.temp_3`"
    else:
        assert issue is None


async def test_the_id_given_instead_is_not_one_a_new_entity_will_have(hass, remote, config_entry, other):
    _as_4_8(hass, "", "sensor.temp")
    _as_4_8(hass, "", "sensor.temp", uuid=OTHER_UUID)
    _has(remote, sensor__temp="a")
    await _start(hass, config_entry, remote, "sensor.temp", prefix="")
    _has(other, sensor__temp="1", sensor__temp_2="2")
    await _start(hass, other.entry, other, "sensor.temp_2", "sensor.temp_3")
    assert other.entry.runtime_data.ids.source_at("sensor.temp_2") == "sensor.temp_2"


async def test_two_remotes_with_the_same_id_part_once_both_are_up(hass, remote, config_entry, other):
    """While the one that has the ID in the registry is offline, the other one goes on as in 4.8."""
    registry = er.async_get(hass)
    _as_4_8(hass, "", "switch.pump")
    _as_4_8(hass, "", "switch.pump", uuid=OTHER_UUID)
    _named(hass, "switch.pump", "Of the garage")
    remote.available = False
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={"service_prefix": "garage_"})
    await hass.config_entries.async_setup(config_entry.entry_id)

    _has(other, switch__pump="1")
    await _start(hass, other.entry, other, "switch.pump")
    assert hass.states.get("switch.pump_2") is None
    assert other.entry.runtime_data.ids.source_at("switch.pump") == "switch.pump"

    _has(remote, switch__pump="a")
    remote.states["switch.pump"] = {"state": "off", "attributes": {}}
    remote.available = True
    await wait_for(lambda: state_of(hass, "switch.pump_2") == "on" and state_of(hass, "switch.pump") == "off")
    await other.set_state("switch.pump", "on", changed=True)
    await wait_for(lambda: hass.states.get("switch.pump_2").attributes.get("changed"))
    assert state_of(hass, "switch.pump") == "off"
    assert (_name(hass, "switch.pump"), registry.async_get("switch.pump").config_entry_id) == (
        "Of the garage", config_entry.entry_id)
    assert _issue(hass, other.entry, "ids_changed").translation_placeholders == {
        "remote": "Workshop", "entities": "- `switch.pump` → `switch.pump_2`"}

    assert await hass.config_entries.async_remove(other.entry.entry_id)
    assert _issue(hass, other.entry, "ids_changed") is None


async def test_names_crossed_between_two_remotes(hass, remote, config_entry, other):
    """An entity renamed to the ID another remote uses: each gets back the ID its state has."""
    _as_4_8(hass, "garage_", "sensor.temp")
    er.async_get(hass).async_update_entity("sensor.garage_temp", new_entity_id="sensor.temp")
    _as_4_8(hass, "", "sensor.temp", uuid=OTHER_UUID)
    _has(other, sensor__temp="1")
    await _start(hass, other.entry, other, "sensor.temp")
    _has(remote, sensor__temp="a")
    await _start(hass, config_entry, remote, "sensor.garage_temp", "sensor.temp")
    assert hass.states.get("sensor.temp_2") is None
    assert other.entry.runtime_data.ids.source_at("sensor.temp") == "sensor.temp"
    assert er.async_get(hass).async_get("sensor.temp").config_entry_id == other.entry.entry_id


async def test_a_long_list_of_changes_is_cut(hass, remote, config_entry, monkeypatch, caplog):
    monkeypatch.setattr(registry_ids, "MAX_LINES", 2)
    for name in "abcd":
        _as_4_8(hass, "garage_", f"switch.{name}")
        er.async_get(hass).async_update_entity(f"switch.garage_{name}", new_entity_id=f"switch.my_{name}")
    _has(remote, switch__a=None, switch__b=None, switch__c=None, switch__d=None)
    await _start(hass, config_entry, remote, *(f"switch.garage_{name}" for name in "abcd"))
    lines = _issue(hass, config_entry, "renames_reset").translation_placeholders["entities"].splitlines()
    assert lines == ["- `switch.garage_a` (`switch.my_a`)", "- `switch.garage_b` (`switch.my_b`)", "- … (+2)"]
    assert "switch.my_d" in caplog.text


async def test_4_8_finds_its_entries_again(hass, remote, config_entry):
    """Back to 4.8 after a new prefix and a rename on the remote: it computes the unique ID, and must not make new ones."""
    _as_4_8(hass, "garage_", "switch.pump", "camera.porch")
    _has(remote, switch__pump="r1", camera__porch="c1")
    await _start(hass, config_entry, remote, "switch.garage_pump")
    _has(remote, switch__pool="r1", camera__door="c1")
    await _start(hass, config_entry, remote, "switch.cellar_pool", "camera.cellar_door", prefix="cellar_")
    before = set(er.async_get(hass).entities)
    pool, door = _as_4_8(hass, "cellar_", "switch.pool", "camera.door")
    assert (pool.entity_id, door.entity_id) == ("switch.cellar_pool", "camera.cellar_door")
    assert set(er.async_get(hass).entities) == before


async def test_back_to_4_9_after_a_new_prefix_in_4_8(hass, remote, config_entry):
    """4.8 made new entries, which the user has set since: these are kept."""
    _as_4_8(hass, "", "light.lamp")
    _has(remote, light__lamp="r1")
    await _start(hass, config_entry, remote, "light.lamp", prefix="")
    _as_4_8(hass, "cave_", "light.lamp")
    _named(hass, "light.cave_lamp", "Lamp")
    await _start(hass, config_entry, remote, "light.cave_lamp", prefix="cave_")
    assert _name(hass, "light.cave_lamp") == "Lamp"
    _has(remote, light__desk="r1")
    await _start(hass, config_entry, remote, "light.cave_desk")
    assert _name(hass, "light.cave_desk") == "Lamp"


# After: the prefix


@pytest.mark.parametrize("chosen", [False, True])
async def test_removing_the_prefix_keeps_the_settings(hass, remote, config_entry, chosen):
    """With the lines of an older import without a prefix, whose names are the new ones."""
    _as_4_8(hass, "", "switch.pump")
    _as_4_8(hass, "garage_", "switch.pump")
    _named(hass, "switch.garage_pump", "Pool")
    _has(remote, switch__pump="r1")
    await _start(hass, config_entry, remote, "switch.garage_pump")
    if chosen:
        er.async_get(hass).async_update_entity("switch.garage_pump", new_entity_id="switch.my_pump")
        await wait_for(lambda: state_of(hass, "switch.my_pump") == "on")
    expected = "switch.my_pump" if chosen else "switch.pump"
    await _start(hass, config_entry, remote, expected, prefix="")
    assert _name(hass, expected) == "Pool"
    assert _states(hass) == {expected}


async def test_a_prefix_that_is_in_a_name(hass, remote, config_entry):
    """`pump` becomes `garage_pump`, the ID another entity has until now."""
    _as_4_8(hass, "", "switch.pump", "switch.garage_pump")
    _named(hass, "switch.pump", "Well")
    _named(hass, "switch.garage_pump", "Garage")
    _has(remote, switch__pump="1", switch__garage_pump="2")
    await _start(hass, config_entry, remote, "switch.pump", "switch.garage_pump", prefix="")
    await _start(hass, config_entry, remote, "switch.garage_garage_pump", "switch.garage_pump", prefix="garage_")
    assert (_name(hass, "switch.garage_pump"), _name(hass, "switch.garage_garage_pump")) == ("Well", "Garage")
    await _start(hass, config_entry, remote, "switch.pump", "switch.garage_pump", prefix="")
    assert (_name(hass, "switch.pump"), _name(hass, "switch.garage_pump")) == ("Well", "Garage")


async def test_two_entities_exchange_their_names(hass, remote, config_entry):
    _as_4_8(hass, "garage_", "switch.a", "switch.b")
    _named(hass, "switch.garage_a", "First")
    _named(hass, "switch.garage_b", "Second")
    _has(remote, switch__a="1", switch__b="2")
    await _start(hass, config_entry, remote, "switch.garage_a", "switch.garage_b")
    ids = config_entry.runtime_data.ids
    ids.release("switch.a"), ids.release("switch.b")
    ids.attach(["switch.a", "switch.b"], {"switch.a": "2", "switch.b": "1"})
    assert (_name(hass, "switch.garage_a"), _name(hass, "switch.garage_b")) == ("Second", "First")


async def test_a_prefix_changed_before_the_first_connection(hass, remote, config_entry):
    """Set up offline by 4.9, and the prefix changed meanwhile."""
    _as_4_8(hass, "garage_", "switch.pump")
    _named(hass, "switch.garage_pump", "Pool")
    _has(remote, switch__pump="r1")
    remote.available = False
    await setup_entry(hass, config_entry)
    await hass.config_entries.async_unload(config_entry.entry_id)
    remote.available = True
    await _start(hass, config_entry, remote, "switch.cellar_pump", prefix="cellar_")
    assert _name(hass, "switch.cellar_pump") == "Pool"
    assert _states(hass) == {"switch.cellar_pump"}


@pytest.mark.parametrize("new", ["cellar_", ""])
async def test_a_power_cut_after_a_new_prefix(hass, remote, config_entry, new):
    """The new prefix was saved, the registry not yet: it is as 4.8 left it."""
    _as_4_8(hass, "garage_", "switch.pump")
    _named(hass, "switch.garage_pump", "Pool")
    _has(remote, switch__pump="r1")
    await _start(hass, config_entry, remote, "switch.garage_pump")
    await _start(hass, config_entry, remote, "switch.garage_pump")  # a reload does not mean the registry is saved
    await hass.config_entries.async_unload(config_entry.entry_id)
    er.async_get(hass).async_update_entity_options("switch.garage_pump", DOMAIN, None)
    expected = f"switch.{new}pump"
    await _start(hass, config_entry, remote, expected, prefix=new)
    assert _name(hass, expected) == "Pool"
    hass.data.pop(f"{DOMAIN}_noted")  # Home Assistant restarts
    await _start(hass, config_entry, remote, expected)
    assert "noted_prefix" not in config_entry.data  # the registry has the notes


async def test_the_new_id_belongs_to_a_local_entity(hass, remote, config_entry, caplog):
    er.async_get(hass).async_get_or_create("switch", "demo", "x", suggested_object_id="cellar_pump")
    hass.states.async_set("switch.cellar_pump", "local")
    _has(remote, switch__pump="r1")
    await _start(hass, config_entry, remote, "switch.garage_pump")
    await _start(hass, config_entry, remote, "switch.garage_pump", prefix="cellar_")
    assert "keeps its ID" in caplog.text
    assert state_of(hass, "switch.cellar_pump") == "local"


async def test_a_prefix_changed_in_yaml_while_home_assistant_starts(hass, remote, config_entry):
    """The ID of a new entity is one that waits for the end of the start to change; a camera is among those."""
    _has(remote, switch__pump="r1", camera__porch="c1")
    await _start(hass, config_entry, remote, "switch.garage_pump", "camera.garage_porch")
    _named(hass, "switch.garage_pump", "Pool")
    hass.set_state(CoreState.starting)
    await _start(hass, config_entry, remote, "switch.garage_pump", "camera.garage_porch", prefix="")
    await remote.set_state("light.desk", "on")
    await wait_for(lambda: state_of(hass, "light.desk") == "on")
    assert _states(hass) == {"switch.garage_pump", "camera.garage_porch", "light.desk"}
    # Interrupted there, it starts over
    await _start(hass, config_entry, remote, "switch.garage_pump", "camera.garage_porch")
    remote.registry_ids["switch.garage_pump"] = "r2"
    await remote.set_state("switch.garage_pump", "on")
    await wait_for(lambda: _states(hass) == {"switch.pump", "switch.garage_pump", "camera.porch", "light.desk"})
    assert (_name(hass, "switch.pump"), _name(hass, "switch.garage_pump")) == ("Pool", None)
    hass.set_state(CoreState.running)


async def test_an_entity_with_the_unique_id_of_one_that_is_gone(hass, remote, config_entry):
    """`pump` is gone; without the prefix, `garage_pump` gets its unique ID and its ID, not its settings."""
    _as_4_8(hass, "garage_", "switch.pump", "switch.lamp")
    _named(hass, "switch.garage_pump", "Pool")
    _has(remote, switch__lamp="r2")
    await _start(hass, config_entry, remote, "switch.garage_lamp")
    _has(remote, switch__lamp="r2", switch__garage_pump="r3")
    await _start(hass, config_entry, remote, "switch.lamp", "switch.garage_pump", prefix="")
    assert _name(hass, "switch.garage_pump") is None
    _has(remote, switch__lamp="r2", switch__garage_pump="r3", switch__pump="r1")
    await _start(hass, config_entry, remote, "switch.garage_pump", "switch.pump")
    assert _name(hass, "switch.pump") == "Pool"


# After: the remote


@pytest.mark.parametrize("chosen", [False, True])
@pytest.mark.parametrize("linked", [True, False])
async def test_renamed_on_the_remote(hass, remote, config_entry, chosen, linked):
    _as_4_8(hass, "garage_", "switch.pump")
    _named(hass, "switch.garage_pump", "Pool")
    _has(remote, switch__pump="r1", light__desk="r2")
    await _start(hass, config_entry, remote, "switch.garage_pump")
    if chosen:
        er.async_get(hass).async_update_entity("switch.garage_pump", new_entity_id="switch.my_pump")
        await wait_for(lambda: state_of(hass, "switch.my_pump") == "on")
    expected = "switch.my_pump" if chosen else "switch.garage_well"
    if linked:
        remote.registry_ids = {"switch.well": "r1", "light.desk": "r2"}
        await remote.remove_state("switch.pump")
        await remote.set_state("switch.well", "on")
        await wait_for(lambda: config_entry.runtime_data.ids.source_at(expected) == "switch.well")
    else:
        _has(remote, switch__well="r1", light__desk="r2")
        await _start(hass, config_entry, remote, expected)
    assert _name(hass, expected) == "Pool"
    assert _states(hass) == {expected, "light.garage_desk"}
    assert config_entry.runtime_data.ids.source_at(expected) == "switch.well"


async def test_an_old_name_is_used_again(hass, remote, config_entry):
    """`pump_2` takes the name `pump`, whose entry is still there."""
    _as_4_8(hass, "", "switch.pump", "switch.pump_2")
    _named(hass, "switch.pump_2", "New one")
    _has(remote, switch__pump_2="2")
    await _start(hass, config_entry, remote, "switch.pump_2", prefix="")
    _has(remote, switch__pump="2")
    await _start(hass, config_entry, remote, "switch.pump")
    assert _name(hass, "switch.pump") == "New one"


@pytest.mark.parametrize("domain", ["switch", "camera"])
@pytest.mark.parametrize("linked", [True, False])
async def test_a_device_replaced_on_the_remote(hass, remote, config_entry, domain, linked):
    """`pump` was renamed `pump_old`, a new one took its name: automations command the same one as on the remote."""
    _has(remote, **{f"{domain}__pump": "r1"})
    await _start(hass, config_entry, remote, f"{domain}.garage_pump")
    _named(hass, f"{domain}.garage_pump", "Old one")
    if linked:
        remote.registry_ids = {f"{domain}.pump": "r2", f"{domain}.pump_old": "r1"}
        await remote.set_state(f"{domain}.pump_old", "idle" if domain == "camera" else "on")
    else:
        _has(remote, **{f"{domain}__pump": "r2", f"{domain}__pump_old": "r1"})
        await _start(hass, config_entry, remote)
    await wait_for(lambda: _states(hass) == {f"{domain}.garage_pump", f"{domain}.garage_pump_old"})
    await _settled(hass, config_entry)
    assert _name(hass, f"{domain}.garage_pump_old") == "Old one"
    assert _name(hass, f"{domain}.garage_pump") is None
    assert config_entry.runtime_data.ids.attached() == {f"{domain}.pump", f"{domain}.pump_old"}


async def test_a_remote_that_does_not_tell_its_ids(hass, remote, config_entry):
    """Renamed there, an entity is a new one here, as before: nothing waits for the answer."""
    remote.unknown_commands = {"config/entity_registry/get_entries"}
    _has(remote, switch__pump="r1")
    await _start(hass, config_entry, remote, "switch.garage_pump")
    await remote.remove_state("switch.pump")
    await remote.set_state("switch.well", "on")
    await wait_for(lambda: _states(hass) == {"switch.garage_well"})
    await remote.set_state("switch.pump", "on")
    await wait_for(lambda: _states(hass) == {"switch.garage_well", "switch.garage_pump"})


@pytest.mark.parametrize("domain", ["switch", "camera"])
@pytest.mark.parametrize("tells", [True, False])
async def test_missing_from_the_first_list(hass, remote, config_entry, domain, tells):
    """The remote was starting when this instance was updated: the entity comes later, with what the user set."""
    if not tells:
        remote.unknown_commands = {"config/entity_registry/get_entries"}
    _as_4_8(hass, "garage_", f"{domain}.pump", "light.desk")
    _named(hass, f"{domain}.garage_pump", "Pool")
    _has(remote, light__desk=None)
    await _start(hass, config_entry, remote, "light.garage_desk")
    await remote.set_state(f"{domain}.pump", "idle" if domain == "camera" else "on")
    await wait_for(lambda: f"{domain}.garage_pump" in _states(hass))
    assert _name(hass, f"{domain}.garage_pump") == "Pool"
    assert f"{domain}.garage_pump_2" not in er.async_get(hass).entities


async def test_left_out_then_included_again(hass, remote, config_entry):
    """Months later, with another prefix since."""
    _as_4_8(hass, "garage_", "switch.pump", "switch.b")
    _named(hass, "switch.garage_pump", "Pool")
    _has(remote, switch__pump="1", switch__b="2")
    await _start(hass, config_entry, remote, "switch.garage_b", exclude=["switch.pump"])
    await _start(hass, config_entry, remote, "switch.cellar_b", exclude=["switch.pump"], prefix="cellar_")
    assert _states(hass) == {"switch.cellar_b"}
    await _start(hass, config_entry, remote, "switch.cellar_b", "switch.cellar_pump")
    assert _name(hass, "switch.cellar_pump") == "Pool"


# After: here


async def test_a_remote_reinstalled_and_added_again(hass, remote, config_entry):
    """The lines it left before 4.9 have the IDs: the new entities take them back instead of `_2`."""
    (dead,) = _as_4_8(hass, "garage_", "switch.pump", uuid=OTHER_UUID)
    _has(remote, switch__pump="r1")
    await _start(hass, config_entry, remote, "switch.garage_pump")
    assert er.async_get(hass).async_get("switch.garage_pump").id == dead.id
    assert "switch.garage_pump_2" not in er.async_get(hass).entities


async def test_a_new_entity_whose_id_another_remote_has(hass, remote, config_entry, other, caplog):
    _has(remote, switch__pump="r1")
    await _start(hass, config_entry, remote, "switch.garage_pump")
    _has(other, switch__garage_pump="1")
    await _start(hass, other.entry, other, "switch.garage_pump", "switch.garage_pump_2")
    assert "switch shown as switch.garage_pump_2, because switch.garage_pump belongs to another entity" in caplog.text
    assert _issue(hass, other.entry, "ids_changed") is None  # it never had another one


async def test_an_entry_deleted_here_comes_back(hass, remote, config_entry):
    _has(remote, switch__pump="r1")
    await _start(hass, config_entry, remote, "switch.garage_pump")
    er.async_get(hass).async_remove("switch.garage_pump")
    await remote.set_state("switch.pump", "off")
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "off")
    assert "switch.garage_pump" in er.async_get(hass).entities


async def test_renamed_here_during_an_outage(hass, remote, config_entry):
    """Its value from before is under the new ID too: it comes back when the filter leaves the new value out."""
    _has(remote, switch__pump="r1")
    remote.states["sensor.temp"] = {"state": "20", "attributes": {}}
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={
        **config_entry.options, "filter": [{"entity_id": "sensor.temp", "above": 100.0}]})
    await _start(hass, config_entry, remote, "switch.garage_pump")
    remote.available = False
    await remote.drop()
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "unavailable")
    er.async_get(hass).async_update_entity("switch.garage_pump", new_entity_id="switch.my_pump")
    er.async_get(hass).async_update_entity("sensor.garage_temp", new_entity_id="sensor.my_temp")
    await wait_for(lambda: state_of(hass, "switch.my_pump") == "unavailable")
    remote.states["sensor.temp"]["state"] = "500"
    remote.available = True
    await wait_for(lambda: _states(hass) == {"switch.my_pump"})
    assert state_of(hass, "sensor.my_temp") == "20"
    assert hass.states.get("switch.garage_pump") is None


async def test_groups_name_their_members_as_they_are_here(hass, remote, config_entry):
    _has(remote, switch__pump="r1", group__all="g")
    remote.states["group.all"]["attributes"] = {"entity_id": ["switch.pump", "switch.unknown"]}
    await _start(hass, config_entry, remote, "switch.garage_pump", "group.garage_all")
    er.async_get(hass).async_update_entity("switch.garage_pump", new_entity_id="switch.my_pump")
    await hass.async_block_till_done()
    await remote.set_state("group.all", "on", entity_id=["switch.pump", "switch.unknown"], n=1)
    await wait_for(lambda: hass.states.get("group.garage_all").attributes.get("n"))
    assert hass.states.get("group.garage_all").attributes["entity_id"] == ["switch.my_pump", "switch.garage_unknown"]


async def test_a_rename_home_assistant_refuses_loses_nothing(hass, remote, config_entry, caplog):
    _has(remote, switch__pump="r1")
    await _start(hass, config_entry, remote, "switch.garage_pump")
    with patch.object(er.EntityRegistry, "async_update_entity", autospec=True, side_effect=_refusing_renames()):
        await _start(hass, config_entry, remote, "switch.garage_pump", prefix="cellar_")
    assert "could not rename an entity" in caplog.text
    await wait_for(lambda: connection_state(hass) == "connected")
    with patch.object(er.EntityRegistry, "async_update_entity", autospec=True, side_effect=_refusing_renames()):
        assert not config_entry.runtime_data.ids._rename("switch.pump", "switch.other")
    assert _states(hass) == {"switch.garage_pump"}


def _refusing_renames():
    update = er.EntityRegistry.async_update_entity

    def refuse(self, entity_id, **changes):
        if "new_entity_id" in changes:
            raise ValueError("no")
        return update(self, entity_id, **changes)

    return refuse


# Rare cases


def _no_prefix(hass, entry):
    if hass.config_entries.async_get_entry(entry.entry_id) is None:
        entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options={**entry.options, "entity_prefix": ""})


async def _all_settled(hass, *entries):
    for _ in range(3):
        for entry in entries:
            await _settled(hass, entry)


async def _both(hass, *pairs):
    """Two remotes set up, as at a start of Home Assistant, which come up in this order."""
    for entry, fake in pairs:
        fake.available = False
        if hass.config_entries.async_get_entry(entry.entry_id) is None:
            entry.add_to_hass(hass)
    await hass.config_entries.async_setup(pairs[0][0].entry_id)
    await hass.async_block_till_done()
    for entry, fake in pairs:
        fake.available = True
        await wait_for(lambda: fake.connections)
        await _settled(hass, entry)
    await _all_settled(hass, *(entry for entry, _ in pairs))


@pytest.mark.parametrize("first", ["garage", "workshop"])
async def test_the_second_remote_takes_the_real_2_of_the_first(hass, remote, config_entry, other, first):
    """garage has temp and, added later, temp_2; workshop has temp, registered as temp_2 in between."""
    _as_4_8(hass, "", "sensor.temp")
    _as_4_8(hass, "", "sensor.temp", uuid=OTHER_UUID)  # -> sensor.temp_2
    _as_4_8(hass, "", "sensor.temp_2")  # -> sensor.temp_2_2, state written to sensor.temp_2
    _no_prefix(hass, config_entry)
    _has(remote, sensor__temp="a", sensor__temp_2="b")
    _has(other, sensor__temp="1")
    order = [(config_entry, remote), (other.entry, other)]
    await _both(hass, *(order if first == "garage" else order[::-1]))
    ids = config_entry.runtime_data.ids
    shown = {s: ids.entity_id(s) for s in ids.attached()}
    issues = [i.translation_placeholders for e in (config_entry, other.entry) if (i := _issue(hass, e, "ids_changed"))]
    assert shown == {"sensor.temp": "sensor.temp", "sensor.temp_2": "sensor.temp_2"}, issues  # as in 4.8


async def test_a_name_chosen_for_the_second_remote_survives_a_prefix(hass, remote, config_entry, other):
    """Same ID on two remotes, the user had renamed one of them; then follows the advice to add a prefix."""
    _as_4_8(hass, "", "sensor.temp")
    _as_4_8(hass, "", "sensor.temp", uuid=OTHER_UUID)
    er.async_get(hass).async_update_entity("sensor.temp_2", new_entity_id="sensor.workshop_heat")
    _no_prefix(hass, config_entry)
    _has(remote, sensor__temp="a")
    _has(other, sensor__temp="1")
    await _start(hass, config_entry, remote, "sensor.temp")
    await _start(hass, other.entry, other, "sensor.temp", "sensor.workshop_heat")
    await _start(hass, other.entry, other, prefix="ws_")
    assert "sensor.workshop_heat" in _states(hass)


@pytest.mark.parametrize("holder", ["offline", "removed there"])
async def test_a_prefix_applies_to_an_entity_not_decided(hass, remote, config_entry, other, holder):
    """The holder of the ID is not seen: a prefix on the second remote must still part them, as in 4.8."""
    _as_4_8(hass, "", "sensor.temp", "light.desk")
    _as_4_8(hass, "", "sensor.temp", uuid=OTHER_UUID)
    _no_prefix(hass, config_entry)
    if holder == "offline":
        remote.available = False
        await hass.config_entries.async_setup(config_entry.entry_id)
    else:
        _has(remote, light__desk="a")
        await _start(hass, config_entry, remote, "light.desk")
    _has(other, sensor__temp="1")
    await _start(hass, other.entry, other, "sensor.temp")
    await _start(hass, other.entry, other, prefix="ws_")
    assert "sensor.ws_temp" in _states(hass)


@pytest.mark.parametrize("backwards", [False, True])
async def test_settings_seen_on_a_real_2(hass, remote, config_entry, backwards):
    """temp is registered as temp_2 (its ID was taken then), a real temp_2 came later: 4.8 shows on sensor.temp_2 the
    state of the real one, with the name set on that line."""
    registry = er.async_get(hass)
    registry.async_get_or_create("sensor", "demo", "x", suggested_object_id="garage_temp")
    _as_4_8(hass, "garage_", "sensor.temp", "sensor.temp_2")
    registry.async_remove("sensor.garage_temp")
    assert set(registry.entities) == {"sensor.garage_temp_2", "sensor.garage_temp_2_2"}
    _named(hass, "sensor.garage_temp_2", "Freezer")
    _has(remote, sensor__temp="1", sensor__temp_2="2")
    if backwards:
        remote.states = dict(reversed(remote.states.items()))
    await _start(hass, config_entry, remote, "sensor.garage_temp", "sensor.garage_temp_2")
    assert _name(hass, "sensor.garage_temp_2") == "Freezer"
    assert _issue(hass, config_entry, "renames_reset") is None


async def test_no_answer_once_does_not_forget_the_source_id(hass, remote, config_entry, monkeypatch):
    """The remote is too busy at its start to answer: later renames there must still be followed."""
    _has(remote, camera__porch="c1", light__desk="d")
    await _start(hass, config_entry, remote, "camera.garage_porch")
    _named(hass, "camera.garage_porch", "Mine")
    monkeypatch.setattr(link_module, "LIST_TIMEOUT", 0.2)
    remote.silent_commands = {"config/entity_registry/get_entries"}
    await _start(hass, config_entry, remote, "camera.garage_porch")
    remote.silent_commands = set()
    monkeypatch.setattr(link_module, "LIST_TIMEOUT", 300)
    await _start(hass, config_entry, remote, "camera.garage_porch")
    _has(remote, camera__door="c1", light__desk="d")
    await _start(hass, config_entry, remote, "camera.garage_door")
    assert _name(hass, "camera.garage_door") == "Mine"


async def test_no_answer_switch(hass, remote, config_entry, monkeypatch):
    """Same with a plain entity that came back after the remote's restart."""
    _has(remote, switch__pump="r1", light__desk="d")
    await _start(hass, config_entry, remote, "switch.garage_pump")
    _named(hass, "switch.garage_pump", "Mine")
    monkeypatch.setattr(link_module, "LIST_TIMEOUT", 0.2)
    remote.silent_commands = {"config/entity_registry/get_entries"}
    await remote.remove_state("switch.pump")
    await wait_for(lambda: "switch.garage_pump" not in _states(hass))
    await remote.set_state("switch.pump", "on")
    await wait_for(lambda: "switch.garage_pump" in _states(hass))
    remote.silent_commands = set()
    monkeypatch.setattr(link_module, "LIST_TIMEOUT", 300)
    _has(remote, switch__well="r1", light__desk="d")
    await _start(hass, config_entry, remote, "switch.garage_well")
    assert _name(hass, "switch.garage_well") == "Mine"


async def test_replaced_across_two_batches(hass, remote, config_entry, monkeypatch):
    """pump renamed pump_old, a new pump: asked in two batches (500 held at the start of both, cameras or restored)."""
    monkeypatch.setattr(link_module, "ORIGINS_PER_CALL", 1)
    _has(remote, camera__pump="r1")
    await _start(hass, config_entry, remote, "camera.garage_pump")
    _named(hass, "camera.garage_pump", "Old one")
    _has(remote, camera__pump="r2", camera__pump_old="r1")
    await _start(hass, config_entry, remote, "camera.garage_pump", "camera.garage_pump_old")
    assert _name(hass, "camera.garage_pump_old") == "Old one"


async def test_cameras_in_a_chain_at_the_end_of_the_start(hass, remote, config_entry):
    """Prefix set in YAML, applied while the cameras are live: porch -> garage_porch -> garage_garage_porch."""
    _has(remote, camera__porch="1", camera__garage_porch="2")
    await _start(hass, config_entry, remote, "camera.porch", "camera.garage_porch", prefix="")
    _named(hass, "camera.porch", "A")
    _named(hass, "camera.garage_porch", "B")
    hass.set_state(CoreState.starting)
    await _start(hass, config_entry, remote, "camera.porch", "camera.garage_porch", prefix="garage_")
    hass.set_state(CoreState.running)
    config_entry.runtime_data.ids.follow_late()
    await hass.async_block_till_done()
    await wait_for(lambda: _states(hass) == {"camera.garage_porch", "camera.garage_garage_porch"})
    assert (_name(hass, "camera.garage_porch"), _name(hass, "camera.garage_garage_porch")) == ("A", "B")
    cameras = config_entry.runtime_data.cameras
    assert {s: c.entity_id for s, c in cameras.items()} == {
        "camera.porch": "camera.garage_porch", "camera.garage_porch": "camera.garage_garage_porch"}


async def test_deleted_entry_with_a_chosen_id_leaves_no_state(hass, remote, config_entry):
    _has(remote, switch__pump="r1")
    await _start(hass, config_entry, remote, "switch.garage_pump")
    er.async_get(hass).async_update_entity("switch.garage_pump", new_entity_id="switch.my_pump")
    await wait_for(lambda: state_of(hass, "switch.my_pump") == "on")
    er.async_get(hass).async_remove("switch.my_pump")
    await remote.set_state("switch.pump", "off")
    await wait_for(lambda: "off" in {s.state for s in hass.states.async_all()})
    assert [s.entity_id for s in hass.states.async_all("switch")] in (["switch.my_pump"], ["switch.garage_pump"])


async def test_renamed_in_4_9_while_left_out(hass, remote, config_entry):
    """Renamed by the user under 4.9, before its remote or its filter let it through."""
    _as_4_8(hass, "garage_", "switch.pump", "switch.b")
    _has(remote, switch__pump="1", switch__b="2")
    await _start(hass, config_entry, remote, "switch.garage_b", exclude=["switch.pump"])
    er.async_get(hass).async_update_entity("switch.garage_pump", new_entity_id="switch.pool")
    await _start(hass, config_entry, remote, "switch.garage_b")
    assert "switch.pool" in _states(hass)


async def test_camera_of_4_6_whose_line_is_swapped_when_live(hass, remote, config_entry, other):
    """4.6 cameras, IDs crossed with another remote that connects later."""
    _as_4_8(hass, "garage_", "camera.x")
    er.async_get(hass).async_update_entity("camera.garage_x", new_entity_id="camera.x")
    _as_4_8(hass, "", "camera.x", uuid=OTHER_UUID)
    _has(other, camera__x="1")
    await _start(hass, other.entry, other)
    _has(remote, camera__x="a")
    await _start(hass, config_entry, remote)
    await _all_settled(hass, config_entry, other.entry)
    assert _states(hass) == {"camera.x", "camera.garage_x"}
    assert other.entry.runtime_data.ids.source_at("camera.x") == "camera.x"


async def test_a_dead_line_deleted_before_the_update_does_not_come_back(hass, remote, config_entry):
    """The user deletes the unavailable `_2` line, then updates. Home Assistant 2026.12 restores deleted entries."""
    registry = er.async_get(hass)
    registry.async_get_or_create("switch", "demo", "x", suggested_object_id="garage_pump")
    _as_4_8(hass, "garage_", "switch.pump")
    registry.async_remove("switch.garage_pump")
    registry.async_remove("switch.garage_pump_2")  # what was left; the state is on switch.garage_pump
    _has(remote, switch__pump="r1")
    await _start(hass, config_entry, remote)
    assert _states(hass) == {"switch.garage_pump"}


async def test_replaced_by_a_renamed_one_while_the_link_was_down(hass, remote, config_entry):
    """pump deleted there, pump_new renamed pump, link down; the user sets it up here; it is renamed again, link up."""
    _has(remote, switch__pump="r1", switch__pump_new="r2")
    await _start(hass, config_entry, remote, "switch.garage_pump", "switch.garage_pump_new")
    _has(remote, switch__pump="r2")
    await _start(hass, config_entry, remote, "switch.garage_pump")
    _named(hass, "switch.garage_pump", "Pool")
    remote.registry_ids = {"switch.well": "r2"}
    await remote.remove_state("switch.pump")
    await remote.set_state("switch.well", "on")
    await wait_for(lambda: _states(hass) == {"switch.garage_well"})
    assert _name(hass, "switch.garage_well") == "Pool"


async def test_the_message_survives_a_reload_before_the_answer(hass, remote, config_entry):
    _as_4_8(hass, "garage_", "switch.pump")
    er.async_get(hass).async_update_entity("switch.garage_pump", new_entity_id="switch.pool")
    _has(remote, switch__pump="r1")
    remote.silent_commands = {"config/entity_registry/get_entries"}
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await wait_for(lambda: "switch.garage_pump" in _states(hass))
    remote.silent_commands = set()
    await _start(hass, config_entry, remote, "switch.garage_pump")
    assert _issue(hass, config_entry, "renames_reset")


@pytest.mark.parametrize("domain", ["switch", "camera"])
async def test_a_disabled_remote_comes_back_as_it_was(hass, remote, config_entry, domain):
    from homeassistant.config_entries import ConfigEntryDisabler
    _has(remote, **{f"{domain}__a": "1", f"{domain}__b": "2"})
    await _start(hass, config_entry, remote, f"{domain}.garage_a", f"{domain}.garage_b")
    er.async_get(hass).async_update_entity(f"{domain}.garage_a", new_entity_id=f"{domain}.my_a", name="A")
    await hass.async_block_till_done()
    await hass.config_entries.async_set_disabled_by(config_entry.entry_id, ConfigEntryDisabler.USER)
    await hass.async_block_till_done()
    assert not _states(hass)
    await hass.config_entries.async_set_disabled_by(config_entry.entry_id, None)
    await wait_for(lambda: _states(hass) == {f"{domain}.my_a", f"{domain}.garage_b"})
    assert _name(hass, f"{domain}.my_a") == "A"
    assert not [e for e in er.async_get(hass).entities.values() if e.disabled_by]


async def test_more_than_500(hass, remote, config_entry):
    """A new prefix, and all renamed on the remote, link down."""
    remote.states = {f"switch.s{n}": {"state": "on", "attributes": {}} for n in range(1200)}
    remote.registry_ids = {f"switch.s{n}": f"r{n}" for n in range(1200)}
    await _start(hass, config_entry, remote)
    for n in range(1200):
        _named(hass, f"switch.garage_s{n}", f"N{n}")
    remote.states = {f"switch.s{n + 1}": {"state": "on", "attributes": {}} for n in range(1200)}
    remote.states |= {f"switch.t{n}": {"state": "on", "attributes": {}} for n in range(600, 1200)}
    for n in range(600, 1200):
        del remote.states[f"switch.s{n + 1}"]
    remote.registry_ids = {s: "r" + (s[8:] if s[7] == "t" else s[8:]) for s in remote.states}
    remote.registry_ids["switch.s600"] = "new"
    remote.states.pop("switch.s600")
    await _start(hass, config_entry, remote, prefix="cave_")
    await wait_for(lambda: len(_states(hass)) == len(remote.states))
    wrong = [s for s, i in remote.registry_ids.items() if s in remote.states and i[1:].isdigit()
             and _name(hass, "switch.cave_" + s[7:]) != "N" + i[1:]]
    assert not wrong, (len(wrong), wrong[:5])


async def test_label_filter_and_a_rename_there(hass, remote, config_entry):
    remote.labels = {"main": "Main"}
    remote.registry_entities = [{"ei": "switch.pump", "lb": ["main"]}, {"ei": "switch.b", "lb": ["main"]}]
    _has(remote, switch__pump="1", switch__b="2", switch__c="3")
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, "include_labels": ["main"]})
    await _start(hass, config_entry, remote, "switch.garage_pump")
    _named(hass, "switch.garage_pump", "Pool")
    # the label goes, then comes back
    for labels in ([], ["main"]):
        remote.registry_entities = [{"ei": "switch.pump", "lb": labels}, {"ei": "switch.b", "lb": ["main"]}]
        await remote.push_event({"action": "update"}, "entity_registry_updated")
        await wait_for(lambda: ("switch.garage_pump" in _states(hass)) == bool(labels))
    assert _name(hass, "switch.garage_pump") == "Pool"
    remote.registry_entities = [{"ei": "switch.well", "lb": ["main"]}, {"ei": "switch.b", "lb": ["main"]}]
    remote.registry_ids = {"switch.well": "1", "switch.b": "2", "switch.c": "3"}
    await remote.push_event({"action": "update"}, "entity_registry_updated")
    await remote.remove_state("switch.pump")
    await remote.set_state("switch.well", "on")
    await wait_for(lambda: _states(hass) == {"switch.garage_b", "switch.garage_well"})
    assert _name(hass, "switch.garage_well") == "Pool"


@pytest.mark.parametrize("why", ["chosen", "other remote"])
async def test_a_new_entity_does_not_take_the_state_of_a_live_one(hass, remote, config_entry, other, why):
    """The ID a new entity would have is the one another entity of the same remote has."""
    _has(remote, switch__pump="r1")
    if why == "chosen":
        await _start(hass, config_entry, remote, "switch.garage_pump")
        er.async_get(hass).async_update_entity("switch.garage_pump", new_entity_id="switch.garage_lamp")
        await wait_for(lambda: state_of(hass, "switch.garage_lamp") == "on")
        remote.registry_ids["switch.lamp"] = "r2"
        await remote.set_state("switch.lamp", "on")
        await wait_for(lambda: "switch.garage_lamp_2" in _states(hass))
        await _settled(hass, config_entry)
        assert _states(hass) == {"switch.garage_lamp", "switch.garage_lamp_2"}
        return
    await _start(hass, config_entry, remote, "switch.pump", prefix="")
    _has(other, switch__pump="1", switch__pump_2="2")
    await _start(hass, other.entry, other)
    assert _states(hass) == {"switch.pump", "switch.pump_2", "switch.pump_2_2"}

async def test_actions_reach_it(hass, remote, config_entry):
    """Consequence of the one above: the action is not sent either."""
    _has(remote, switch__pump="r1")
    await _start(hass, config_entry, remote, "switch.garage_pump")
    er.async_get(hass).async_update_entity("switch.garage_pump", new_entity_id="switch.garage_lamp")
    await wait_for(lambda: state_of(hass, "switch.garage_lamp") == "on")
    remote.registry_ids["switch.lamp"] = "r2"
    await remote.set_state("switch.lamp", "on")
    await wait_for(lambda: "switch.garage_lamp_2" in _states(hass))
    hass.bus.async_fire("call_service", {"domain": "switch", "service": "turn_off",
                                         "service_data": {"entity_id": "switch.garage_lamp"}})
    await wait_for(lambda: remote.service_calls, timeout=1)
    assert remote.service_calls[0]["service_data"]["entity_id"] == ["switch.pump"]


async def test_a_power_cut_after_a_prefix_that_some_names_had(hass, remote, config_entry):
    """Without a prefix until now: `garage_pump` is not `pump` with the new one."""
    _as_4_8(hass, "", "switch.garage_pump")
    _named(hass, "switch.garage_pump", "Pool")
    _has(remote, switch__garage_pump="r1")
    await _start(hass, config_entry, remote, "switch.garage_pump", prefix="")
    await hass.config_entries.async_unload(config_entry.entry_id)
    er.async_get(hass).async_update_entity_options("switch.garage_pump", DOMAIN, None)
    await _start(hass, config_entry, remote, "switch.garage_garage_pump", prefix="garage_")
    assert _name(hass, "switch.garage_garage_pump") == "Pool"


async def test_a_new_prefix_in_yaml_keeps_the_noted_one(hass, remote, config_entry):
    """The data of the entry is replaced by the one of the YAML section."""
    from custom_components.remote_homeassistant import _async_update_config_entry_if_from_yaml
    _as_4_8(hass, "garage_", "switch.pump")
    _has(remote, switch__pump="r1")
    await _start(hass, config_entry, remote, "switch.garage_pump")
    yaml = {key: value for key, value in config_entry.data.items() if key != "noted_prefix"}
    await _async_update_config_entry_if_from_yaml(
        hass, {config_entry.unique_id: config_entry}, {**yaml, "entity_prefix": "cellar_"}, 1)
    await wait_for(lambda: _states(hass) == {"switch.cellar_pump"})
    assert config_entry.data["noted_prefix"] == "garage_"


async def test_back_with_the_name_of_another_one_that_is_gone(hass, remote, config_entry):
    """`a` was left out for long, `b` is removed, then `a` comes back as `b`: its id tells which one it is."""
    _has(remote, switch__a="r1", switch__b="r2", light__desk="d")
    await _start(hass, config_entry, remote, "switch.garage_a", "switch.garage_b")
    _named(hass, "switch.garage_a", "A")
    _named(hass, "switch.garage_b", "B")
    _has(remote, switch__b="r2", light__desk="d")
    await _start(hass, config_entry, remote, "switch.garage_b")
    await remote.remove_state("switch.b")
    await wait_for(lambda: _states(hass) == {"light.garage_desk"})
    remote.registry_ids["switch.b"] = "r1"
    await remote.set_state("switch.b", "on")
    await wait_for(lambda: "switch.garage_b" in _states(hass))
    assert _name(hass, "switch.garage_b") == "A"


async def test_a_device_replaced_and_no_second_answer(hass, remote, config_entry, monkeypatch):
    """The remote told where the old one is, not what the new one is: it is not the old one."""
    monkeypatch.setattr(link_module, "LIST_TIMEOUT", 0.2)
    _has(remote, switch__pump="r1")
    await _start(hass, config_entry, remote, "switch.garage_pump")
    _named(hass, "switch.garage_pump", "Old one")
    remote.registry_ids = {"switch.pump": "r2", "switch.pump_old": "r1"}
    handle = remote._handle

    async def once(ws, msg):
        await handle(ws, msg)
        if msg["type"] == "config/entity_registry/get_entries":
            remote.silent_commands = {msg["type"]}

    monkeypatch.setattr(remote, "_handle", once)
    await remote.set_state("switch.pump_old", "on")
    await wait_for(lambda: _states(hass) == {"switch.garage_pump", "switch.garage_pump_old"})
    await _settled(hass, config_entry)
    assert (_name(hass, "switch.garage_pump_old"), _name(hass, "switch.garage_pump")) == ("Old one", None)
    remote.silent_commands = set()
    monkeypatch.setattr(remote, "_handle", handle)
    await _start(hass, config_entry, remote, "switch.garage_pump")
    assert config_entry.runtime_data.ids.by_source_id() == {"r1": "switch.pump_old", "r2": "switch.pump"}


async def test_the_groups_follow_a_rename(hass, remote, config_entry):
    def members():
        return hass.states.get("group.garage_all").attributes["entity_id"]

    _has(remote, switch__pump="r1", switch__lamp="r2")
    remote.states["group.all"] = {"state": "on", "attributes": {"entity_id": ["switch.pump", "switch.lamp"]}}
    remote.states["group.odd"] = {"state": "on", "attributes": {"entity_id": 42}}
    remote.states["sensor.reference"] = {"state": "on", "attributes": {"entity_id": ["switch.garage_pump"]}}
    await _start(hass, config_entry, remote, "group.garage_all", "group.garage_odd", "sensor.garage_reference")
    er.async_get(hass).async_update_entity("switch.garage_pump", new_entity_id="switch.my_pump")
    await wait_for(lambda: members() == ["switch.my_pump", "switch.garage_lamp"])
    await wait_for(lambda: state_of(hass, "switch.my_pump") == "on")
    assert hass.states.get("sensor.garage_reference").attributes["entity_id"] == ["switch.garage_pump"]  # as on the remote
    # A prefix applied at the end of the start
    hass.set_state(CoreState.starting)
    await _start(hass, config_entry, remote, "switch.garage_lamp", prefix="cellar_")
    hass.set_state(CoreState.running)
    config_entry.runtime_data._follow_late(hass)
    await wait_for(lambda: hass.states.get("group.cellar_all")
                   and hass.states.get("group.cellar_all").attributes["entity_id"] == ["switch.my_pump", "switch.cellar_lamp"])


async def test_the_diagnostics_do_not_tell_a_former_prefix(hass, remote, config_entry, other):
    from custom_components.remote_homeassistant.diagnostics import async_get_config_entry_diagnostics
    _as_4_8(hass, "family_", "sensor.temp")
    _as_4_8(hass, "family_", "sensor.temp", "sensor.removed", uuid=OTHER_UUID)
    _has(remote, sensor__temp="a")
    _has(other, sensor__temp="1")
    await _start(hass, config_entry, remote, "sensor.family_temp", prefix="family_")
    await _start(hass, other.entry, other, "sensor.family_temp_2", prefix="family_")
    await _start(hass, other.entry, other, "sensor.site_temp", prefix="site_")
    diagnostics = await async_get_config_entry_diagnostics(hass, other.entry)
    assert "changed_by_4_9" in str(diagnostics) and "family" not in str(diagnostics)


async def test_a_group_listed_before_its_members(hass, remote, config_entry, other):
    """The other remote has the same ID: the group is about the entity of its own remote."""
    _has(remote, switch__pump="r1")
    await _start(hass, config_entry, remote, "switch.pump", prefix="")
    other.states["group.all"] = {"state": "on", "attributes": {"entity_id": ["switch.pump"]}}
    other.states["switch.pump"] = ON
    await _start(hass, other.entry, other, "group.all", "switch.pump_2")
    assert hass.states.get("group.all").attributes["entity_id"] == ["switch.pump_2"]


def _entries(hass, uuid):
    return [e.entity_id for e in er.async_get(hass).entities.values() if e.unique_id.startswith(f"{uuid[:16]}_")]


@pytest.mark.parametrize("old", [True, False], ids=["old remote", "filtering remote"])
async def test_settled_when_the_two_were_never_up_together(hass, remote, config_entry, other, old):
    """The one without the ID was away when the other came: the ID is settled when it is back."""
    if old:
        other.unknown_commands = {"subscribe_entities"}
    _as_4_8(hass, "", "switch.pump")
    _as_4_8(hass, "", "switch.pump", uuid=OTHER_UUID)
    remote.available = False
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={"service_prefix": "garage_"})
    await hass.config_entries.async_setup(config_entry.entry_id)
    _has(other, switch__pump="1")
    await _start(hass, other.entry, other, "switch.pump")
    other.available = False
    await other.drop()
    await wait_for(lambda: state_of(hass, "switch.pump") == "unavailable")
    remote.states["switch.pump"] = {"state": "off", "attributes": {}}
    remote.registry_ids["switch.pump"] = "a"
    remote.available = True
    await wait_for(lambda: state_of(hass, "switch.pump") == "off")
    await _settled(hass, config_entry)
    other.available = True
    await wait_for(lambda: other.connection_count == 2)
    await _settled(hass, other.entry)
    await wait_for(lambda: state_of(hass, "switch.pump_2") == "on" and state_of(hass, "switch.pump") == "off")


async def test_an_id_chosen_here_is_not_given_to_a_new_entity(hass, remote, config_entry):
    """Even while the entity that has it is missing: automations here use that ID."""
    _has(remote, switch__gate="g", switch__lamp="l")
    await _start(hass, config_entry, remote, "switch.gate", prefix="")
    er.async_get(hass).async_update_entity("switch.gate", new_entity_id="switch.pool", name="Mine")
    await hass.async_block_till_done()
    remote.available = False
    await remote.drop()
    _has(remote, switch__pool="p", switch__lamp="l")
    remote.available = True
    await wait_for(lambda: remote.connection_count == 2)
    await _settled(hass, config_entry)
    assert _name(hass, "switch.pool") == "Mine"
    assert state_of(hass, "switch.pool_2") == "on"
    _has(remote, switch__pool="p", switch__lamp="l", switch__gate="g")
    await remote.set_state("switch.gate", "off")
    await remote.drop()
    await wait_for(lambda: state_of(hass, "switch.pool") == "off")


@pytest.mark.parametrize("old", [True, False], ids=["old remote", "filtering remote"])
@pytest.mark.parametrize("known", ["l", None])
async def test_a_member_added_after_its_group(hass, remote, config_entry, other, old, known):
    if old:
        other.unknown_commands = {"subscribe_entities"}
    _has(remote, switch__pump="r1")
    await _start(hass, config_entry, remote, "switch.pump", prefix="")
    _has(other, switch__lamp=known)
    await _start(hass, other.entry, other, "switch.lamp")
    other.registry_ids["switch.pump"] = "1"
    await other.set_state("group.all", "on", entity_id=["switch.pump"])
    await other.set_state("switch.pump", "on")
    await wait_for(lambda: state_of(hass, "switch.pump_2") == "on")
    await wait_for(lambda: hass.states.get("group.all").attributes["entity_id"] == ["switch.pump_2"])


async def test_the_first_entity_with_an_entry_there(hass, remote, config_entry):
    remote.states["sensor.other"] = {"state": "1", "attributes": {}}
    await setup_entry(hass, config_entry)
    await _settled(hass, config_entry)
    remote.registry_ids["sensor.temp"] = "t"
    remote.registry_options["sensor.temp"] = {"sensor": {"display_precision": 1}}
    await remote.set_state("sensor.temp", "1.234")
    await wait_for(lambda: state_of(hass, "sensor.garage_temp") == "1.234")
    await wait_for(lambda: er.async_get(hass).async_get("sensor.garage_temp").options[DOMAIN].get("source_id") == "t")
    assert er.async_get(hass).async_get("sensor.garage_temp")._as_display_dict.get("dp") == 1


async def test_removing_a_remote_not_seen_since_the_update(hass, remote, config_entry, other):
    _as_4_8(hass, "garage_", "switch.pump", "switch.left_out")
    _as_4_8(hass, "", "switch.pump", uuid=OTHER_UUID)
    remote.available = False
    await setup_entry(hass, config_entry)
    assert len(_entries(hass, REMOTE_UUID)) == 2
    assert await hass.config_entries.async_remove(config_entry.entry_id)
    await hass.async_block_till_done()
    assert _entries(hass, REMOTE_UUID) == []
    assert _entries(hass, OTHER_UUID) == ["switch.pump"]


async def test_a_rename_out_of_the_copied_ones_undoes_the_copy(hass, remote, config_entry):
    _has(remote, switch__a="r1", switch__lamp="r2")
    remote.entity_categories = {"0": "config"}
    remote.registry_entities = [{"ei": "switch.a", "ec": 0}, {"ei": "switch.lamp"}]
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, options={**config_entry.options, "registry_metadata_entities": ["switch.a"]})
    await _start(hass, config_entry, remote, "switch.garage_a")
    await wait_for(lambda: er.async_get(hass).async_get("switch.garage_a").entity_category)
    _has(remote, switch__b="r1", switch__lamp="r2")
    remote.registry_entities = [{"ei": "switch.b"}, {"ei": "switch.lamp"}]
    await _start(hass, config_entry, remote, "switch.garage_b")
    await _start(hass, config_entry, remote, "switch.garage_b")
    assert er.async_get(hass).async_get("switch.garage_b").entity_category is None


async def test_the_diagnostics_do_not_tell_the_prefix_of_one_that_is_gone(hass, remote, config_entry):
    from custom_components.remote_homeassistant.diagnostics import async_get_config_entry_diagnostics
    _has(remote, sensor__temp="a", sensor__gone="b")
    await _start(hass, config_entry, remote, "sensor.family_temp", "sensor.family_gone", prefix="family_")
    await remote.remove_state("sensor.gone")
    await _start(hass, config_entry, remote, "sensor.site_temp", prefix="site_")
    await wait_for(lambda: connection_state(hass) == "connected")
    diagnostics = str(await async_get_config_entry_diagnostics(hass, config_entry))
    assert "gone" in diagnostics and "family" not in diagnostics


async def test_the_answers_stay_under_the_size_limit(hass, remote, config_entry, monkeypatch):
    """Answers must stay under the size limit of the link: over it, the link closes and asks the same again."""
    _has(remote, switch__a="1", switch__b="2", switch__c="3")
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, data={**config_entry.data, "max_message_size": 8192})
    await _start(hass, config_entry, remote, "switch.garage_c")
    assert remote.received["config/entity_registry/get_entries"] == 2


async def test_a_new_entity_with_the_id_chosen_for_a_member(hass, remote, config_entry):
    """The group is about the member renamed here, not about the new one."""
    _has(remote, switch__lamp="l")
    remote.states["group.all"] = {"state": "on", "attributes": {"entity_id": ["switch.lamp"]}}
    await _start(hass, config_entry, remote, "switch.lamp", "group.all", prefix="")
    er.async_get(hass).async_update_entity("switch.lamp", new_entity_id="switch.pump")
    await wait_for(lambda: hass.states.get("group.all").attributes["entity_id"] == ["switch.pump"])
    remote.registry_ids["switch.pump"] = "p"
    await remote.set_state("switch.pump", "on")
    await wait_for(lambda: state_of(hass, "switch.pump_2") == "on")
    assert hass.states.get("group.all").attributes["entity_id"] == ["switch.pump"]


@pytest.mark.parametrize("most", [1, 2, 3, 500])
async def test_renames_in_a_chain_over_several_answers(hass, remote, config_entry, monkeypatch, most):
    monkeypatch.setattr(link_module, "ORIGINS_PER_CALL", most)
    answer, questions = remote._handle, []

    async def note_size(ws, msg):
        questions.append(len(msg.get("entity_ids", ())))
        await answer(ws, msg)

    monkeypatch.setattr(remote, "_handle", note_size)
    _has(remote, switch__a="1", switch__b="2", switch__c="3", switch__d="4", switch__z="9")
    await _start(hass, config_entry, remote, *(f"switch.garage_{name}" for name in "abcdz"))
    for name in "abcdz":
        _named(hass, f"switch.garage_{name}", f"Was {name}")
    remote.available = False
    await remote.drop()
    _has(remote, switch__b="1", switch__c="2", switch__d="3", switch__e="4", switch__z="9")
    remote.available = True
    await wait_for(lambda: remote.connection_count == 2)
    await _settled(hass, config_entry)
    await wait_for(lambda: state_of(hass, "switch.garage_e") == "on")
    await _settled(hass, config_entry)
    assert {name: _name(hass, f"switch.garage_{name}") for name in "bcdez"} == {
        "b": "Was a", "c": "Was b", "d": "Was c", "e": "Was d", "z": "Was z"}
    assert 0 < max(questions) <= most


async def test_a_state_between_the_two_answers_about_a_replaced_device(hass, remote, config_entry, monkeypatch):
    _has(remote, switch__pump="1")
    await _start(hass, config_entry, remote, "switch.pump", prefix="")
    er.async_get(hass).async_update_entity("switch.pump", new_entity_id="switch.pool")
    await wait_for(lambda: state_of(hass, "switch.pool") == "on")
    remote.registry_ids = {"switch.pump": "2", "switch.well": "1"}
    answer, questions = remote._handle, []

    async def state_before_the_second_answer(ws, msg):
        if msg["type"] == "config/entity_registry/get_entries":
            questions.append(msg["entity_ids"])
            if len(questions) == 2:
                await remote.set_state("switch.well", "off")
        await answer(ws, msg)

    monkeypatch.setattr(remote, "_handle", state_before_the_second_answer)
    await remote.set_state("switch.well", "on")
    await wait_for(lambda: len(questions) >= 2 and state_of(hass, "switch.pump") == "on")
    await _settled(hass, config_entry)
    assert (state_of(hass, "switch.pool"), state_of(hass, "switch.pump")) == ("off", "on")
    assert hass.states.get("switch.well") is None


async def test_renames_in_a_chain_that_leave_no_name_free(hass, remote, config_entry):
    """b is now c, a is now b, and a new device is a: every name known before is still there."""
    _has(remote, switch__a="1", switch__b="2", switch__z="9")
    await _start(hass, config_entry, remote, "switch.garage_a", "switch.garage_b", "switch.garage_z")
    for name in "abz":
        _named(hass, f"switch.garage_{name}", f"Was {name}")
    remote.available = False
    await remote.drop()
    _has(remote, switch__a="3", switch__b="1", switch__c="2", switch__z="9")
    remote.available = True
    await wait_for(lambda: state_of(hass, "switch.garage_c") == "on")
    await _settled(hass, config_entry)
    assert {name: _name(hass, f"switch.garage_{name}") for name in "abcz"} == {
        "a": None, "b": "Was a", "c": "Was b", "z": "Was z"}


async def test_an_entry_from_before_whose_id_was_given_since(hass, remote, config_entry):
    """The user gave it to another entity of the same remote, that is missing now."""
    _as_4_8(hass, "", "switch.pump")
    er.async_get(hass).async_update_entity("switch.pump", new_entity_id="switch.tmp")
    _has(remote, switch__lamp="l", switch__z="z")
    await _start(hass, config_entry, remote, "switch.lamp", prefix="")
    er.async_get(hass).async_update_entity("switch.lamp", new_entity_id="switch.pump")
    await wait_for(lambda: state_of(hass, "switch.pump") == "on")
    await remote.remove_state("switch.lamp")
    await wait_for(lambda: hass.states.get("switch.pump") is None)
    remote.registry_ids["switch.pump"] = "p"
    await remote.set_state("switch.pump", "on")
    await wait_for(lambda: state_of(hass, "switch.tmp") == "on")
    assert hass.states.get("switch.pump") is None


async def test_a_member_whose_id_another_one_has(hass, remote, config_entry):
    _has(remote, switch__lamp="l")
    await _start(hass, config_entry, remote, "switch.lamp", prefix="")
    er.async_get(hass).async_update_entity("switch.lamp", new_entity_id="switch.pump")
    await wait_for(lambda: state_of(hass, "switch.pump") == "on")
    remote.registry_ids["switch.pump"] = "p"
    await remote.set_state("group.water", "on", entity_id=["switch.pump"])
    await remote.set_state("switch.pump", "on")
    await wait_for(lambda: state_of(hass, "switch.pump_2") == "on")
    await _settled(hass, config_entry)
    assert hass.states.get("group.water").attributes["entity_id"] == ["switch.pump_2"]


async def test_back_without_the_first_prefix(hass, remote, config_entry):
    """The line of that prefix is still there, the settings are on the other one."""
    _as_4_8(hass, "", "switch.pump")
    _as_4_8(hass, "garage_", "switch.pump")
    _named(hass, "switch.garage_pump", "Pool")
    _has(remote, switch__z="z")
    await _start(hass, config_entry, remote, "switch.garage_z", prefix="garage_")
    _has(remote, switch__z="z", switch__pump="p")
    await _start(hass, config_entry, remote, "switch.pump", prefix="")
    assert _name(hass, "switch.pump") == "Pool"


@pytest.mark.parametrize("then", ["gone", "unloaded"])
async def test_an_offline_remote_leaves_the_state_of_the_one_that_has_the_id(hass, remote, config_entry, other, then):
    _as_4_8(hass, "", "switch.pump")
    _as_4_8(hass, "", "switch.pump", uuid=OTHER_UUID)
    remote.available = False
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={"service_prefix": "garage_"})
    await hass.config_entries.async_setup(config_entry.entry_id)
    _has(other, switch__pump="1", switch__z="z")
    await _start(hass, other.entry, other, "switch.pump")
    other.available = False
    await other.drop()
    await wait_for(lambda: state_of(hass, "switch.pump") == "unavailable")
    _has(remote, switch__pump="a")
    remote.available = True
    await wait_for(lambda: state_of(hass, "switch.pump") == "on")
    await _settled(hass, config_entry)
    if then == "unloaded":
        assert await hass.config_entries.async_unload(other.entry.entry_id)
    else:
        _has(other, switch__z="z")
        other.available = True
        await wait_for(lambda: state_of(hass, "switch.z") == "on")
        await _settled(hass, other.entry)
    assert state_of(hass, "switch.pump") == "on"


async def test_hidden_on_the_remote_while_the_link_starts(hass, remote, config_entry, monkeypatch):
    _has(remote, switch__pump="1", switch__z="z")
    await _start(hass, config_entry, remote, "switch.garage_pump")
    _has(remote, switch__z="z")
    await hass.config_entries.async_unload(config_entry.entry_id)
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, "exclude_hidden": True})
    answer, seen = remote._handle, []
    hass.bus.async_listen("state_changed", callback(
        lambda event: seen.append((event.data["entity_id"], getattr(event.data["new_state"], "state", None)))))

    async def hidden_before_the_states(ws, msg):
        if msg["type"] == "subscribe_entities" and "switch.pump" not in remote.states:
            _has(remote, switch__z="z", switch__pump="1")
            remote.registry_entities = [{"ei": "switch.pump", "hb": True}]
            await remote.push_event({"action": "create", "entity_id": "switch.pump"}, "entity_registry_updated")
        await answer(ws, msg)

    monkeypatch.setattr(remote, "_handle", hidden_before_the_states)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await wait_for(lambda: state_of(hass, "switch.garage_z") == "on")
    await wait_for(lambda: config_entry.runtime_data._placement_stale is False)
    await _settled(hass, config_entry)
    assert ("switch.garage_pump", "on") not in seen


async def test_a_slow_first_list_asks_nothing_more(hass, remote, config_entry, monkeypatch):
    """The remote says yes, then sends the states: nothing is gone in between."""
    _has(remote, switch__pump="1", switch__lamp="2")
    await _start(hass, config_entry, remote, "switch.garage_pump", "switch.garage_lamp")
    answer, asked = remote._handle, len(remote.asked_about)

    class Slow:
        def __init__(self, ws):
            self.ws = ws

        async def send_json(self, message):
            if message["type"] == "event":
                await asyncio.sleep(0.2)
            await self.ws.send_json(message)

    async def slow(ws, msg):
        await answer(Slow(ws) if msg["type"] == "subscribe_entities" else ws, msg)

    monkeypatch.setattr(remote, "_handle", slow)
    await _start(hass, config_entry, remote, "switch.garage_pump", "switch.garage_lamp")
    await _settled(hass, config_entry)
    assert len(remote.asked_about) == asked


async def test_a_rename_out_of_the_copied_ones_while_the_link_is_up(hass, remote, config_entry):
    _has(remote, switch__a="r1", switch__lamp="r2")
    remote.entity_categories = {"0": "config"}
    remote.registry_entities = [{"ei": "switch.a", "ec": 0}, {"ei": "switch.lamp"}]
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, options={**config_entry.options, "registry_metadata_entities": ["switch.a"]})
    await _start(hass, config_entry, remote, "switch.garage_a")
    await wait_for(lambda: er.async_get(hass).async_get("switch.garage_a").entity_category)
    remote.registry_ids = {"switch.b": "r1", "switch.lamp": "r2"}
    remote.registry_entities = [{"ei": "switch.b"}, {"ei": "switch.lamp"}]
    await remote.push_event({"action": "update", "entity_id": "switch.b", "old_entity_id": "switch.a",
                             "changes": {"entity_id": "switch.a"}}, "entity_registry_updated")
    await remote.remove_state("switch.a")
    await remote.set_state("switch.b", "on")
    await wait_for(lambda: state_of(hass, "switch.garage_b") == "on")
    await wait_for(lambda: er.async_get(hass).async_get("switch.garage_b").entity_category is None)


async def test_decimals_changed_while_hidden(hass, remote, config_entry):
    def shown():
        return er.async_get(hass).async_get("sensor.garage_temp")._as_display_dict.get("dp")

    async def registry(hidden, decimals):
        remote.registry_entities = [{"ei": "sensor.temp", "hb": hidden}]
        remote.registry_options["sensor.temp"] = {"sensor": {"display_precision": decimals}}
        await remote.push_event({"action": "update", "entity_id": "sensor.temp",
                                 "changes": {"options": {}, "hidden_by": None}}, "entity_registry_updated")

    _has(remote, sensor__temp="t", switch__z="z")
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, "exclude_hidden": True})
    await registry(False, 1)
    await _start(hass, config_entry, remote, "sensor.garage_temp")
    assert shown() == 1
    await registry(True, 1)
    await wait_for(lambda: hass.states.get("sensor.garage_temp") is None)
    await registry(True, 3)
    await registry(False, 3)
    await wait_for(lambda: state_of(hass, "sensor.garage_temp") == "on")
    await wait_for(lambda: shown() == 3)


async def test_too_many_devices_for_the_message_size(hass, remote, config_entry, monkeypatch):
    """Copying them is optional: it must not close every connection."""
    _has(remote, switch__pump="1")
    remote.registry_entities = [{"ei": "switch.pump", "di": "d0"}]
    answer = remote._handle

    async def large(ws, msg):
        if msg["type"] == "config/device_registry/list":
            remote.received[msg["type"]] += 1
            await ws.send_json({"id": msg["id"], "type": "result", "success": True, "result": [
                {"id": f"d{i}", "name": "x" * 100} for i in range(2000)]})
        else:
            await answer(ws, msg)

    monkeypatch.setattr(remote, "_handle", large)
    monkeypatch.setattr(link_module, "REGISTRY_DELAY", 0)
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, data={**config_entry.data, "max_message_size": 65536},
        options={**config_entry.options, "registry_metadata_entities": ["switch.pump"]})
    await hass.config_entries.async_setup(config_entry.entry_id)
    link = config_entry.runtime_data
    await wait_for(lambda: link._metadata_too_big == 2)
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "on")
    await _settled(hass, config_entry)
    await asyncio.sleep(0.3)
    assert connection_state(hass) == "connected"
    assert remote.received["config/device_registry/list"] == 2  # once more, in case another message was the large one


async def test_large_message_that_was_not_the_devices(hass, remote, config_entry, monkeypatch):
    """It closed the connection while they were asked for: they are copied at the next one."""
    _has(remote, switch__pump="1")
    remote.registry_entities = [{"ei": "switch.pump", "di": "d"}]
    remote.devices = [{"id": "d", "name": "Pump"}]
    answer = remote._handle

    async def large_event_first(ws, msg):
        if msg["type"] == "config/device_registry/list" and not remote.received[msg["type"]]:
            remote.received[msg["type"]] += 1
            await ws.send_json({"id": 1, "type": "event", "event": "x" * 100000})
        else:
            await answer(ws, msg)

    monkeypatch.setattr(remote, "_handle", large_event_first)
    monkeypatch.setattr(link_module, "REGISTRY_DELAY", 0)
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, data={**config_entry.data, "max_message_size": 65536},
        options={**config_entry.options, "registry_metadata_entities": ["switch.pump"]})
    await hass.config_entries.async_setup(config_entry.entry_id)
    await wait_for(lambda: remote.received["config/device_registry/list"] == 2)
    await wait_for(lambda: er.async_get(hass).async_get("switch.garage_pump").device_id is not None)


def _hide_and_show(link, entity_id, state):
    """What a filter refresh does when the remote hides an entity, then when it shows it again."""
    link._remote_states.pop(entity_id, None)
    link._release_held()
    link._remote_states[entity_id] = (state, {})
    link._relay(entity_id, state, {})


@pytest.mark.parametrize("replaced", [False, True])
async def test_left_out_between_two_answers(hass, remote, config_entry, monkeypatch, replaced):
    """Then let through again: relayed in the end, but not before the one that has its entry is parted from it."""
    monkeypatch.setattr(link_module, "ORIGINS_PER_CALL", 1)
    _has(remote, switch__pump="1", switch__z="z")
    await _start(hass, config_entry, remote, "switch.pump", prefix="")
    er.async_get(hass).async_update_entity("switch.pump", new_entity_id="switch.pool")
    await wait_for(lambda: state_of(hass, "switch.pool") == "on")
    remote.available = False
    await remote.drop()
    if replaced:
        _has(remote, switch__pump="2", switch__well="1", switch__yard="3", switch__z="z")
        first, last = "switch.well", "switch.yard"
    else:
        _has(remote, switch__a="4", switch__pump="1", switch__yard="3", switch__z="z")
        first, last = "switch.a", "switch.yard"
    answer, asked = remote._handle, []

    async def shown_again_before_the_last_answer(ws, msg):
        if msg["type"] == "config/entity_registry/get_entries":
            if last in msg["entity_ids"] and not asked:
                asked.append(first in config_entry.runtime_data._source_ids)
                _hide_and_show(config_entry.runtime_data, first, "off")
        await answer(ws, msg)

    monkeypatch.setattr(remote, "_handle", shown_again_before_the_last_answer)
    remote.available = True
    await wait_for(lambda: state_of(hass, last) == "on")
    await _settled(hass, config_entry)
    assert asked == [True]
    if replaced:
        assert (state_of(hass, "switch.pool"), state_of(hass, "switch.pump")) == ("off", "on")
        assert hass.states.get("switch.well") is None
    else:
        assert (state_of(hass, "switch.a"), state_of(hass, "switch.pool")) == ("off", "on")


async def test_hidden_while_the_link_starts_after_the_update(hass, remote, config_entry, monkeypatch):
    """The answer about its ID comes before the one about what is hidden: it still waits for that one."""
    monkeypatch.setattr(link_module, "REGISTRY_DELAY", 0.3)
    _as_4_8(hass, "garage_", "switch.pump")
    _has(remote, switch__z="z")
    answer, seen = remote._handle, []
    hass.bus.async_listen("state_changed", callback(
        lambda event: seen.append((event.data["entity_id"], getattr(event.data["new_state"], "state", None)))))

    async def hidden_before_the_states(ws, msg):
        if msg["type"] == "subscribe_entities" and "switch.pump" not in remote.states:
            _has(remote, switch__z="z", switch__pump="1")
            remote.registry_entities = [{"ei": "switch.pump", "hb": True}]
            await remote.push_event({"action": "create", "entity_id": "switch.pump"}, "entity_registry_updated")
        await answer(ws, msg)

    monkeypatch.setattr(remote, "_handle", hidden_before_the_states)
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, "exclude_hidden": True})
    await hass.config_entries.async_setup(config_entry.entry_id)
    await wait_for(lambda: state_of(hass, "switch.garage_z") == "on")
    await wait_for(lambda: config_entry.runtime_data._placement_stale is False)
    await _settled(hass, config_entry)
    assert "switch.pump" in {entity_id for ids in remote.asked_about for entity_id in ([ids] if isinstance(ids, str) else ids)}
    assert ("switch.garage_pump", "on") not in seen


async def _start_while_the_registry_changes(hass, remote, config_entry, monkeypatch, **options):
    """A registry event comes after the registries were read and before the first states."""
    await hass.config_entries.async_unload(config_entry.entry_id)
    hass.config_entries.async_update_entry(
        config_entry, options={**config_entry.options, "exclude_hidden": True, **options})
    answer, sent = remote._handle, []

    async def changed_before_the_states(ws, msg):
        if msg["type"] == "subscribe_entities" and not sent:
            sent.append(True)
            await remote.push_event({"action": "create", "entity_id": "switch.new"}, "entity_registry_updated")
        await answer(ws, msg)

    monkeypatch.setattr(remote, "_handle", changed_before_the_states)
    await hass.config_entries.async_setup(config_entry.entry_id)
    link = config_entry.runtime_data
    await wait_for(lambda: link._list_received and not link._placement_stale)  # the event came before the list
    await _settled(hass, config_entry)


async def test_new_prefix_while_the_registry_changes(hass, remote, config_entry, monkeypatch):
    """One takes the ID the other leaves: they are moved together."""
    _has(remote, switch__pump="1", switch__garage_pump="2")
    remote.registry_entities = [{"ei": "switch.pump"}]
    await _start(hass, config_entry, remote, "switch.pump", "switch.garage_pump", prefix="")
    await _start_while_the_registry_changes(hass, remote, config_entry, monkeypatch, entity_prefix="garage_")
    assert _states(hass) == {"switch.garage_pump", "switch.garage_garage_pump"}


async def test_many_entities_while_the_registry_changes(hass, remote, config_entry, monkeypatch):
    """They get their entries all at once: each time goes through the whole registry."""
    remote.states = {f"switch.s{i}": {"state": "on", "attributes": {}} for i in range(50)}
    await _start(hass, config_entry, remote, "switch.garage_s1")
    scans, entries_of = [], registry_ids._entries_of
    monkeypatch.setattr(registry_ids, "_entries_of", lambda *args: scans.append(1) or entries_of(*args))
    await _start_while_the_registry_changes(hass, remote, config_entry, monkeypatch)
    assert state_of(hass, "switch.garage_s49") == "on"
    assert len(scans) < 15


@pytest.mark.parametrize("customized", [True, False])
async def test_a_late_member_of_a_group_with_other_members_here(hass, remote, config_entry, customized):
    """Chosen here with customize, or no longer told by the remote."""
    _has(remote, switch__lamp="l")
    if customized:
        hass.data[DATA_CUSTOMIZE] = EntityValues({"group.water": {"entity_id": ["switch.local"]}})
    await _start(hass, config_entry, remote, "switch.lamp", prefix="")
    er.async_get(hass).async_update_entity("switch.lamp", new_entity_id="switch.pump")
    await wait_for(lambda: state_of(hass, "switch.pump") == "on")
    await remote.set_state("group.water", "on", entity_id=["switch.pump"])
    await wait_for(lambda: state_of(hass, "group.water") == "on")
    if not customized:
        await remote.set_state("group.water", "off")
        await wait_for(lambda: state_of(hass, "group.water") == "off")
    remote.registry_ids["switch.pump"] = "p"
    await remote.set_state("switch.pump", "on")
    await wait_for(lambda: state_of(hass, "switch.pump_2") == "on")
    await _settled(hass, config_entry)
    assert hass.states.get("group.water").attributes.get("entity_id") == (["switch.local"] if customized else None)


async def test_an_offline_remote_leaves_no_state_nobody_updates(hass, remote, config_entry, other):
    """The one that has the ID shows nothing: a threshold filter leaves its value out."""
    _as_4_8(hass, "", "sensor.temp")
    _as_4_8(hass, "", "sensor.temp", uuid=OTHER_UUID)
    remote.available = False
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={
        "service_prefix": "garage_", "filter": [{"entity_id": "sensor.temp", "below": 10}]})
    await hass.config_entries.async_setup(config_entry.entry_id)
    _has(other, sensor__temp="1", switch__z="z")
    other.states["sensor.temp"]["state"] = "20"
    await _start(hass, other.entry, other, "switch.z")
    assert state_of(hass, "sensor.temp") == "20"
    other.available = False
    await other.drop()
    await wait_for(lambda: state_of(hass, "sensor.temp") == "unavailable")
    _has(remote, sensor__temp="a", switch__y="y")
    remote.states["sensor.temp"]["state"] = "5"
    remote.available = True
    await wait_for(lambda: state_of(hass, "switch.y") == "on")
    await _settled(hass, config_entry)
    await hass.config_entries.async_unload(other.entry.entry_id)
    await remote.remove_state("sensor.temp")
    await wait_for(lambda: hass.states.get("sensor.temp") is None)


async def test_a_replacement_shown_again_before_the_old_one_is_found(hass, remote, config_entry, monkeypatch):
    """The entry of the old one is of an entity that was gone: the name alone does not give it to the new one."""
    monkeypatch.setattr(link_module, "ORIGINS_PER_CALL", 1)
    _has(remote, switch__pump="1", switch__z="z")
    await _start(hass, config_entry, remote, "switch.pump", prefix="")
    er.async_get(hass).async_update_entity("switch.pump", new_entity_id="switch.pool")
    await wait_for(lambda: state_of(hass, "switch.pool") == "on")
    await remote.remove_state("switch.pump")
    await wait_for(lambda: hass.states.get("switch.pool") is None)
    remote.available = False
    await remote.drop()
    _has(remote, switch__pump="2", switch__well="1", switch__z="z")
    remote.states["switch.well"] = {"state": "off", "attributes": {}}
    answer, asked = remote._handle, []

    async def shown_again_before_the_last_answer(ws, msg):
        if msg["type"] == "config/entity_registry/get_entries" and "switch.well" in msg["entity_ids"] and not asked:
            link = config_entry.runtime_data
            asked.append("switch.pump" in link._source_ids)
            states = link._known_states()
            link._got_states([state for state in states if state["entity_id"] != "switch.pump"])
            link._got_states(states)
        await answer(ws, msg)

    monkeypatch.setattr(remote, "_handle", shown_again_before_the_last_answer)
    remote.available = True
    await wait_for(lambda: state_of(hass, "switch.pump") == "on")
    await _settled(hass, config_entry)
    assert asked == [True]
    assert (state_of(hass, "switch.pool"), state_of(hass, "switch.pump")) == ("off", "on")
    assert hass.states.get("switch.well") is None


async def test_a_remote_whose_registry_keeps_changing(hass, remote, config_entry, monkeypatch):
    """What waits for its registries is relayed all the same."""
    _as_4_8(hass, "garage_", "switch.pump")
    _has(remote, switch__z="z", switch__pump=None)
    answer, started = remote._handle, asyncio.Event()

    async def changes_before_the_states(ws, msg):
        if msg["type"] == "subscribe_entities" and not started.is_set():
            await remote.push_event({"action": "update", "device_id": "d"}, "device_registry_updated")
            started.set()
        await answer(ws, msg)

    async def keep_changing():
        await started.wait()
        while True:
            await asyncio.sleep(0.01)
            await remote.push_event({"action": "update", "device_id": "d"}, "device_registry_updated")

    monkeypatch.setattr(remote, "_handle", changes_before_the_states)
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, "exclude_hidden": True})
    changes = asyncio.create_task(keep_changing())
    try:
        await hass.config_entries.async_setup(config_entry.entry_id)
        await wait_for(lambda: state_of(hass, "switch.garage_pump") == "on")
    finally:
        changes.cancel()


async def test_too_many_devices_told_too_late(hass, remote, config_entry, monkeypatch):
    """The large answer comes after the time allowed for it: it counts all the same."""
    monkeypatch.setattr(link_module, "METADATA_TIMEOUT", 0.05)
    monkeypatch.setattr(link_module, "REGISTRY_DELAY", 0)
    _has(remote, switch__pump="1")
    answer = remote._handle

    async def large_and_late(ws, msg):
        if msg["type"] == "config/device_registry/list":
            remote.received[msg["type"]] += 1
            await asyncio.sleep(0.3)
            await ws.send_json({"id": msg["id"], "type": "result", "success": True, "result": ["x" * 100000]})
        else:
            await answer(ws, msg)

    monkeypatch.setattr(remote, "_handle", large_and_late)
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, data={**config_entry.data, "max_message_size": 65536},
        options={**config_entry.options, "registry_metadata_entities": ["switch.pump"]})
    await hass.config_entries.async_setup(config_entry.entry_id)
    await wait_for(lambda: config_entry.runtime_data._metadata_too_big == 2)
    await wait_for(lambda: connection_state(hass) == "connected")
    await asyncio.sleep(0.6)
    assert connection_state(hass) == "connected"
    assert remote.received["config/device_registry/list"] == 2


# Actions reach the entity they were meant for


async def _two_homes(hass, remote, config_entry, other, **options):
    """The same names on both, without a prefix: the second one has `_2` IDs, and a group."""
    _has(remote, switch__pump="a1", switch__lamp="a2")
    await _start(hass, config_entry, remote, "switch.pump", "switch.lamp", prefix="")
    other.entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(other.entry, options=options)
    _has(other, switch__pump="b1", switch__lamp="b2", group__house=None)
    other.states["group.house"]["attributes"]["entity_id"] = ["switch.pump", "switch.lamp"]
    await _start(hass, other.entry, other, "switch.lamp_2", "group.house")


def _members(hass):
    return hass.states.get("group.house").attributes["entity_id"]


async def test_a_group_never_names_the_entities_of_another_remote(hass, remote, config_entry, other):
    """Its members went away, then one came back: the other one is not the one of the other home."""
    await _two_homes(hass, remote, config_entry, other)
    assert _members(hass) == ["switch.pump_2", "switch.lamp_2"]
    await other.remove_state("switch.pump")
    await other.remove_state("switch.lamp")
    await wait_for(lambda: hass.states.get("switch.lamp_2") is None)
    await other.set_state("switch.lamp", "on")
    await wait_for(lambda: state_of(hass, "switch.lamp_2") == "on")
    await _settled(hass, other.entry)
    assert _members(hass) == ["switch.pump_2", "switch.lamp_2"]
    await other.set_state("group.house", "off", entity_id=["switch.lamp", "switch.pump"])
    await wait_for(lambda: state_of(hass, "group.house") == "off")
    assert _members(hass) == ["switch.lamp_2", "switch.pump_2"]


async def test_a_group_with_a_member_left_out(hass, remote, config_entry, other):
    """It is not relayed, and the ID it would have is an entity of the other home. Once let in, it is named."""
    config_entry.add_to_hass(hass)
    _has(remote, switch__pump="a1", switch__lamp="a2")
    await _two_homes(hass, remote, config_entry, other, filter=[{"entity_id": "switch.pump", "above": 10}])
    other.states["switch.pump"]["state"] = "20"
    other.entry.runtime_data.ids.release("switch.pump")
    er.async_get(hass).async_remove("switch.pump_2")
    await other.set_state("group.house", "off", entity_id=["switch.pump", "switch.lamp"])
    await wait_for(lambda: state_of(hass, "group.house") == "off")
    assert _members(hass) == ["switch.lamp_2"]
    await other.set_state("switch.pump", "on")
    await wait_for(lambda: state_of(hass, "switch.pump_2") == "on")
    assert _members(hass) == ["switch.pump_2", "switch.lamp_2"]


def _turn_off(hass, *entity_ids):
    hass.bus.async_fire("call_service", {
        "domain": "switch", "service": "turn_off", "service_data": {"entity_id": list(entity_ids)}})


async def _replaced_during_an_outage(hass, remote, config_entry):
    _has(remote, switch__pump="1", switch__lamp="2")
    await _start(hass, config_entry, remote, "switch.pump", prefix="")
    er.async_get(hass).async_update_entity("switch.pump", new_entity_id="switch.pool")
    await wait_for(lambda: state_of(hass, "switch.pool") == "on")
    remote.available = False
    await remote.drop()
    await wait_for(lambda: state_of(hass, "switch.pool") == "unavailable")
    _has(remote, switch__pump="3", switch__well="1", switch__lamp="2")


async def test_an_action_as_soon_as_the_link_is_back(hass, remote, config_entry, caplog):
    """The device was replaced meanwhile: nothing is sent to the new one."""
    await _replaced_during_an_outage(hass, remote, config_entry)
    sent = []

    @callback
    def back(event):
        if not sent and event.data["entity_id"] == "switch.pool" and event.data["old_state"].state == "unavailable":
            sent.append(True)
            _turn_off(hass, "switch.pool")

    hass.bus.async_listen("state_changed", back)
    remote.available = True
    await wait_for(lambda: "was not sent" in caplog.text)
    await _settled(hass, config_entry)
    assert remote.service_calls == []
    _turn_off(hass, "switch.pool")
    await wait_for(lambda: remote.service_calls)
    assert remote.service_calls[0]["service_data"]["entity_id"] == ["switch.well"]


async def test_an_action_when_the_remote_does_not_tell_in_time(hass, remote, config_entry, monkeypatch, caplog):
    """Not sent to what may be another device; what is known does not wait for it."""
    monkeypatch.setattr(link_module, "IDENTIFY_TIMEOUT", 0.2, raising=False)
    await _replaced_during_an_outage(hass, remote, config_entry)
    remote.silent_commands = {"config/entity_registry/get_entries"}
    remote.available = True
    await wait_for(lambda: state_of(hass, "switch.pool") == "on")
    _turn_off(hass, "switch.pool")
    await wait_for(lambda: "was not sent" in caplog.text)
    assert remote.service_calls == []


async def test_a_hidden_entity_that_takes_the_name_of_a_shown_one(hass, remote, config_entry):
    _has(remote, switch__pump="1", switch__lamp="2")
    remote.registry_entities = [{"ei": "switch.pump"}, {"ei": "switch.lamp"}, {"ei": "switch.spare", "hb": True}]
    remote.registry_ids["switch.spare"] = "3"
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, "exclude_hidden": True})
    await _start(hass, config_entry, remote, "switch.garage_pump")
    seen = []
    hass.bus.async_listen("state_changed", callback(
        lambda event: seen.append((event.data["new_state"] or event.data["old_state"]).state)))
    remote.registry_ids = {"switch.old": "1", "switch.pump": "3", "switch.lamp": "2"}
    remote.registry_entities = [{"ei": "switch.old"}, {"ei": "switch.lamp"}, {"ei": "switch.pump", "hb": True}]
    for old, new, state in (("switch.pump", "switch.old", "on"), ("switch.spare", "switch.pump", "hidden one")):
        await remote.push_event({"action": "update", "entity_id": new, "old_entity_id": old,
                                 "changes": {"entity_id": old}}, "entity_registry_updated")
        if old in remote.states:
            await remote.remove_state(old)
        await remote.set_state(new, state)
    await wait_for(lambda: state_of(hass, "switch.garage_old") == "on")
    await wait_for(lambda: not config_entry.runtime_data._placement_stale)
    await _settled(hass, config_entry)
    assert "hidden one" not in seen


async def test_copied_category_after_a_rename_told_late(hass, remote, config_entry, monkeypatch):
    """The registries are read again before the remote tells that it is the same entity."""
    _has(remote, switch__a="r1", switch__lamp="r2")
    remote.entity_categories = {"0": "config"}
    remote.registry_entities = [{"ei": "switch.a", "ec": 0}, {"ei": "switch.lamp"}]
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, options={**config_entry.options, "registry_metadata_entities": ["switch.a"]})
    await _start(hass, config_entry, remote, "switch.garage_a")
    await wait_for(lambda: er.async_get(hass).async_get("switch.garage_a").entity_category)
    link, answer = config_entry.runtime_data, remote._handle
    reads = remote.received["config/entity_registry/list_for_display"]

    async def after_the_registries(ws, msg):
        if msg["type"] == "config/entity_registry/get_entries":
            asyncio.create_task(late(ws, msg))
        else:
            await answer(ws, msg)

    async def late(ws, msg):
        await wait_for(lambda: remote.received["config/entity_registry/list_for_display"] > reads and link._metadata_task.done())
        await answer(ws, msg)

    monkeypatch.setattr(remote, "_handle", after_the_registries)
    remote.registry_ids = {"switch.b": "r1", "switch.lamp": "r2"}
    remote.registry_entities = [{"ei": "switch.b"}, {"ei": "switch.lamp"}]
    await remote.push_event({"action": "update", "entity_id": "switch.b", "old_entity_id": "switch.a",
                             "changes": {"entity_id": "switch.a"}}, "entity_registry_updated")
    await remote.remove_state("switch.a")
    await remote.set_state("switch.b", "on")
    await wait_for(lambda: state_of(hass, "switch.garage_b") == "on")
    await _settled(hass, config_entry)
    assert er.async_get(hass).async_get("switch.garage_b").entity_category is None


async def test_the_last_value_of_a_renamed_sensor(hass, remote, config_entry, monkeypatch):
    """A filter leaves its new value out, and another refresh comes before the last answer."""
    monkeypatch.setattr(link_module, "ORIGINS_PER_CALL", 1)
    config_entry.add_to_hass(hass)
    _has(remote, sensor__a="1", switch__lamp="2")
    remote.states["sensor.a"]["state"] = "20"
    hass.config_entries.async_update_entry(
        config_entry, options={**config_entry.options, "filter": [{"entity_id": "sensor.*", "below": 10}]})
    await _start(hass, config_entry, remote, "switch.lamp", prefix="")
    er.async_get(hass).async_update_entity("sensor.a", new_entity_id="sensor.pool")
    await wait_for(lambda: state_of(hass, "sensor.pool") == "20")
    remote.available = False
    await remote.drop()
    _has(remote, sensor__a="3", sensor__b="1", switch__lamp="2", switch__yard="4")
    remote.states["sensor.a"]["state"] = remote.states["sensor.b"]["state"] = "5"
    answer, asked = remote._handle, []

    async def refreshed_before_the_last_answer(ws, msg):
        if msg["type"] == "config/entity_registry/get_entries" and "switch.yard" in msg["entity_ids"] and not asked:
            link = config_entry.runtime_data
            asked.append("sensor.b" in link._source_ids)
            link._got_states([state for state in link._known_states() if state["entity_id"] != "sensor.a"])
        await answer(ws, msg)

    monkeypatch.setattr(remote, "_handle", refreshed_before_the_last_answer)
    remote.available = True
    await wait_for(lambda: state_of(hass, "switch.yard") == "on")
    await _settled(hass, config_entry)
    assert asked == [True]
    assert state_of(hass, "sensor.pool") == "20"


async def test_a_registry_that_changes_during_each_read(hass, remote, config_entry, monkeypatch):
    """What came before a read has its answer in it: it does not wait for the next one."""
    _as_4_8(hass, "garage_", "switch.pump")
    _has(remote, switch__z="z", switch__pump=None)
    answer, reads = remote._handle, []

    async def changes_during_the_read(ws, msg):
        if msg["type"] == "subscribe_entities" and not reads or msg["type"] == "config/entity_registry/list_for_display":
            reads.append(msg["type"])
            await remote.push_event({"action": "update", "entity_id": "switch.z", "changes": {}}, "entity_registry_updated")
        await answer(ws, msg)

    monkeypatch.setattr(remote, "_handle", changes_during_the_read)
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, "exclude_hidden": True})
    await hass.config_entries.async_setup(config_entry.entry_id)
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "on")
    assert config_entry.runtime_data._placement_stale


async def test_devices_told_late_then_other_large_messages(hass, remote, config_entry, monkeypatch):
    """The late answer came: what closes the link after it is not that one."""
    monkeypatch.setattr(link_module, "METADATA_TIMEOUT", 0.05)
    monkeypatch.setattr(link_module, "REGISTRY_DELAY", 0)
    _has(remote, switch__pump="1")
    answer, kind = remote._handle, "config/device_registry/list"

    async def late(ws, msg):
        if msg["type"] == kind:
            remote.received[kind] += 1
            await asyncio.sleep(0.15)
            await ws.send_json({"id": msg["id"], "type": "result", "success": True, "result": []})
        else:
            await answer(ws, msg)

    monkeypatch.setattr(remote, "_handle", late)
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, data={**config_entry.data, "max_message_size": 65536},
        options={**config_entry.options, "registry_metadata_entities": ["switch.pump"]})
    await hass.config_entries.async_setup(config_entry.entry_id)
    for count in (1, 2):
        await wait_for(lambda: remote.received[kind] == count and connection_state(hass) == "connected")
        await asyncio.sleep(0.3)
        await remote.connections[0].send_json({"id": 1, "type": "event", "event": "x" * 100000})
    await wait_for(lambda: remote.received[kind] == 3)


@pytest.mark.parametrize("most", [500, 1])
async def test_one_replaced_and_another_one_gone(hass, remote, config_entry, monkeypatch, most):
    """All are asked for, the answers come together: the new device does not become the old one."""
    monkeypatch.setattr(link_module, "ORIGINS_PER_CALL", most)
    _has(remote, switch__pump="1", switch__fan="2", switch__lamp="3")
    await _start(hass, config_entry, remote, "switch.pump", prefix="")
    er.async_get(hass).async_update_entity("switch.pump", new_entity_id="switch.pool")
    await wait_for(lambda: state_of(hass, "switch.pool") == "on")
    remote.available = False
    await remote.drop()
    _has(remote, switch__pump="4", switch__well="1", switch__lamp="3")
    remote.states["switch.well"]["state"] = "off"
    remote.available = True
    await wait_for(lambda: state_of(hass, "switch.pump") == "on")
    await _settled(hass, config_entry)
    assert (state_of(hass, "switch.pool"), state_of(hass, "switch.pump")) == ("off", "on")


async def test_the_next_one_has_the_name_and_the_last_one_is_gone(hass, remote, config_entry):
    """`fan` is now `pump`, whose device was removed: it keeps its own settings, not those of the removed one."""
    _has(remote, switch__pump="1", switch__fan="2", switch__lamp="3")
    await _start(hass, config_entry, remote, "switch.garage_pump", "switch.garage_fan")
    _named(hass, "switch.garage_pump", "Pump")
    _named(hass, "switch.garage_fan", "Fan")
    remote.available = False
    await remote.drop()
    _has(remote, switch__pump="2", switch__lamp="3", switch__new="1")
    remote.available = True
    await wait_for(lambda: state_of(hass, "switch.garage_new") == "on")
    await _settled(hass, config_entry)
    assert (_name(hass, "switch.garage_pump"), _name(hass, "switch.garage_new")) == ("Fan", "Pump")


async def test_a_group_member_not_relayed_then_its_id_is_taken(hass, remote, config_entry, other):
    """By an entity of the other home, or one the user renamed: the group no longer names that ID."""
    await _two_homes(hass, remote, config_entry, other)
    await other.set_state("group.house", "off", entity_id=["switch.lamp", "switch.heater", "switch.gate"])
    await wait_for(lambda: state_of(hass, "group.house") == "off")
    assert _members(hass) == ["switch.lamp_2", "switch.heater", "switch.gate"]
    remote.registry_ids["switch.heater"] = "a3"
    await remote.set_state("switch.heater", "on")
    await wait_for(lambda: state_of(hass, "switch.heater") == "on")
    assert _members(hass) == ["switch.lamp_2", "switch.gate"]
    er.async_get(hass).async_update_entity("switch.lamp", new_entity_id="switch.gate")
    await wait_for(lambda: state_of(hass, "switch.gate") == "on")
    assert _members(hass) == ["switch.lamp_2"]


def _slow_registry(monkeypatch, remote, *late, in_order=True):
    """Its answers about these entities wait for the returned event."""
    answer, go, order = remote._handle, asyncio.Event(), asyncio.Lock()

    async def handle(ws, msg):
        if msg["type"] == "config/entity_registry/get_entries" and (
                in_order and hasattr(go, "tasks") or set(late).intersection(msg["entity_ids"])):  # it answers in the order it was asked
            async def later():
                async with order:
                    await go.wait()
                    await answer(ws, msg)
            go.tasks = [*getattr(go, "tasks", ()), asyncio.ensure_future(later())]
        else:
            await answer(ws, msg)

    monkeypatch.setattr(remote, "_handle", handle)
    return go


def _call(hass, service, entity_id):
    hass.bus.async_fire("call_service", {
        "domain": "switch", "service": service, "service_data": {"entity_id": entity_id}})


async def _back_with_one_missing(hass, remote, config_entry, monkeypatch, late, in_order=True):
    """All the names are asked for, one per message; those of `late` are not told yet."""
    monkeypatch.setattr(link_module, "ORIGINS_PER_CALL", 1)
    _has(remote, switch__a="1", switch__b="2", switch__c="3")
    await _start(hass, config_entry, remote, "switch.a", prefix="")
    await _settled(hass, config_entry)
    remote.available = False
    await remote.drop()
    await wait_for(lambda: state_of(hass, "switch.a") == "unavailable")
    _has(remote, switch__a="1", switch__b="2")
    go = _slow_registry(monkeypatch, remote, *late, in_order=in_order)
    remote.available = True
    await wait_for(lambda: state_of(hass, "switch.a") == "on" and config_entry.runtime_data._list_received)
    return go


async def test_actions_on_one_entity_keep_their_order(hass, remote, config_entry, monkeypatch):
    """The second one is called once this entity is known, the first one still waits for another."""
    go = await _back_with_one_missing(hass, remote, config_entry, monkeypatch, ["switch.b"])
    _call(hass, "turn_on", ["switch.a", "switch.b"])
    await wait_for(lambda: config_entry.runtime_data._source_ids.get("switch.a") == "1")
    _call(hass, "turn_off", "switch.a")
    await asyncio.sleep(0.2)
    assert remote.service_calls == []
    go.set()
    await wait_for(lambda: len(remote.service_calls) == 2)
    assert [call["service"] for call in remote.service_calls] == ["turn_on", "turn_off"]


async def test_a_waiting_action_keeps_its_data(hass, remote, config_entry, monkeypatch):
    """A script can use the same dictionary for the next one."""
    go = await _back_with_one_missing(hass, remote, config_entry, monkeypatch, ["switch.a", "switch.b"])
    data = {"entity_id": "switch.a", "level": 17}
    hass.bus.async_fire("call_service", {"domain": "switch", "service": "turn_on", "service_data": data})
    await asyncio.sleep(0.1)
    data |= {"entity_id": "switch.b", "level": 25}
    go.set()
    await wait_for(lambda: remote.service_calls)
    assert remote.service_calls[0]["service_data"] == {"entity_id": ["switch.a"], "level": 17}


async def test_a_new_sensor_does_not_hold_the_actions_of_a_switch(hass, remote, config_entry, monkeypatch):
    _has(remote, switch__pump="1", switch__lamp="2")
    await _start(hass, config_entry, remote, "switch.garage_pump")
    await _settled(hass, config_entry)
    remote.available = False
    await remote.drop()
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "unavailable")
    _has(remote, switch__pump="1", switch__lamp="2", sensor__new="3")
    go = _slow_registry(monkeypatch, remote, "sensor.new", in_order=False)
    remote.available = True
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "on")
    _call(hass, "turn_off", "switch.garage_pump")
    await wait_for(lambda: remote.service_calls, 1)
    go.set()
    await _settled(hass, config_entry)


async def test_an_id_given_to_another_entity_while_an_action_waits(hass, remote, config_entry, monkeypatch):
    go = await _back_with_one_missing(hass, remote, config_entry, monkeypatch, ["switch.a", "switch.b"])
    _call(hass, "turn_on", "switch.a")
    await asyncio.sleep(0.1)
    registry = er.async_get(hass)
    registry.async_update_entity("switch.a", new_entity_id="switch.other")
    await wait_for(lambda: hass.states.get("switch.a") is None)
    registry.async_update_entity("switch.b", new_entity_id="switch.a")
    await asyncio.sleep(0.1)
    go.set()
    await wait_for(lambda: remote.service_calls)
    assert remote.service_calls[0]["service_data"]["entity_id"] == ["switch.a"]  # the name there did not change


async def test_decimals_asked_for_do_not_hold_actions(hass, remote, config_entry, monkeypatch):
    """The link has been up for a while: nothing is in doubt."""
    _has(remote, switch__pump="1", sensor__power="2")
    await _start(hass, config_entry, remote, "switch.garage_pump")
    remote.available = False
    await remote.drop()
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "unavailable")
    remote.available = True
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "on")
    await _settled(hass, config_entry)
    await wait_for(lambda: any("entity_registry_updated" in events for events in remote._subscriptions.values()))
    go = _slow_registry(monkeypatch, remote, "sensor.power")
    await remote.push_event({"action": "update", "entity_id": "sensor.power", "changes": {"options": {}}},
                            "entity_registry_updated")
    await wait_for(lambda: not config_entry.runtime_data._origin_task.done())
    _call(hass, "turn_off", "switch.garage_pump")
    await wait_for(lambda: remote.service_calls, 1)
    go.set()
    await _settled(hass, config_entry)


async def _hidden_left_out(hass, remote, config_entry, **sources):
    _has(remote, **sources)
    remote.registry_entities = [{"ei": source} for source in remote.states]
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, "exclude_hidden": True})
    await _start(hass, config_entry, remote, "switch.pump", prefix="")
    await _settled(hass, config_entry)


async def test_a_hidden_entity_does_not_take_the_entry_of_one_away(hass, remote, config_entry):
    """The old one, renamed there without a state, comes back later: the entry is still its own."""
    await _hidden_left_out(hass, remote, config_entry, switch__pump="1", switch__lamp="2")
    link = config_entry.runtime_data
    er.async_get(hass).async_update_entity("switch.pump", new_entity_id="switch.pool")
    await wait_for(lambda: state_of(hass, "switch.pool") == "on")
    await remote.remove_state("switch.pump")
    remote.registry_ids = {"switch.well": "1", "switch.lamp": "2"}
    remote.registry_entities = [{"ei": "switch.well"}, {"ei": "switch.lamp"}]
    await remote.push_event({"action": "update", "entity_id": "switch.well", "old_entity_id": "switch.pump",
                             "changes": {"entity_id": "switch.pump"}}, "entity_registry_updated")
    await wait_for(lambda: link._placement_stale)
    await wait_for(lambda: not link._placement_stale)
    remote.registry_ids["switch.pump"] = "3"
    remote.registry_entities.append({"ei": "switch.pump", "hb": True})
    remote.asked_about = []
    await remote.push_event({"action": "create", "entity_id": "switch.pump"}, "entity_registry_updated")
    await remote.set_state("switch.pump", "off")
    await wait_for(lambda: "switch.pump" in remote.asked_about and not link._placement_stale)
    await _settled(hass, config_entry)
    await remote.set_state("switch.well", "on")
    await wait_for(lambda: state_of(hass, "switch.pool") == "on")
    assert link.ids.source_at("switch.pool") == "switch.well"


async def test_an_entity_hidden_while_the_registries_are_read(hass, remote, config_entry, monkeypatch):
    await _hidden_left_out(hass, remote, config_entry, switch__pump="1", switch__lamp="2")
    link, answer, seen, hidden = config_entry.runtime_data, remote._handle, [], []
    hass.bus.async_listen("state_changed", callback(lambda event: seen.append(event.data["entity_id"])))

    async def handle(ws, msg):
        await answer(ws, msg)
        if msg["type"] == "config/entity_registry/list_for_display" and not hidden:
            hidden.append(True)  # right after the remote read it
            remote.registry_entities[-1]["hb"] = True
            await remote.push_event({"action": "update", "entity_id": "switch.new", "changes": {"hidden_by": None}},
                                    "entity_registry_updated")

    remote.registry_ids["switch.new"] = "3"
    remote.registry_entities.append({"ei": "switch.new"})
    monkeypatch.setattr(remote, "_handle", handle)
    await remote.push_event({"action": "create", "entity_id": "switch.new"}, "entity_registry_updated")
    await remote.set_state("switch.new", "on")
    await wait_for(lambda: hidden and not link._placement_stale)
    await _settled(hass, config_entry)
    assert "switch.new" not in seen


async def test_groups_are_read_once_for_a_whole_list(hass, remote, config_entry, monkeypatch):
    _has(remote, **{f"switch__s{i}": str(i) for i in range(100)}, **{f"group__g{i}": None for i in range(100)})
    for i in range(100):
        remote.states[f"group.g{i}"]["attributes"]["entity_id"] = [f"switch.s{i}"]
    asked = []
    find = link_module.RelayedIds.entity_id
    monkeypatch.setattr(link_module.RelayedIds, "entity_id", lambda ids, source: asked.append(source) or find(ids, source))
    await _start(hass, config_entry, remote, "group.garage_g99")
    await _settled(hass, config_entry)
    assert len(asked) < 3000  # one search per group and per entity would be 20,000
    assert hass.states.get("group.garage_g7").attributes["entity_id"] == ["switch.garage_s7"]


async def test_a_group_member_whose_registry_entry_was_deleted(hass, remote, config_entry):
    """Its state stays until the next one: the group still has it."""
    _has(remote, switch__pump="1", group__all=None)
    remote.states["group.all"]["attributes"]["entity_id"] = ["switch.pump"]
    await _start(hass, config_entry, remote, "switch.garage_pump", "group.garage_all")
    await _settled(hass, config_entry)
    er.async_get(hass).async_remove("switch.garage_pump")
    await hass.async_block_till_done()
    await remote.set_state("group.all", "off", entity_id=["switch.pump"])
    await wait_for(lambda: state_of(hass, "group.garage_all") == "off")
    assert hass.states.get("group.garage_all").attributes["entity_id"] == ["switch.garage_pump"]


async def test_a_device_replaced_while_an_action_waits(hass, remote, config_entry, monkeypatch):
    go = await _back_with_one_missing(hass, remote, config_entry, monkeypatch, ["switch.a", "switch.b"])
    _call(hass, "turn_off", ["switch.a", "switch.b"])
    await asyncio.sleep(0.1)
    remote.registry_ids["switch.a"] = "9"
    go.set()
    await wait_for(lambda: remote.service_calls)
    assert remote.service_calls[0]["service_data"]["entity_id"] == ["switch.b"]


async def test_a_new_hidden_entity_on_a_registry_that_keeps_changing(hass, remote, config_entry, monkeypatch):
    """It came after the other reads: its own first one is not the last resort."""
    await _hidden_left_out(hass, remote, config_entry, switch__pump="1", switch__lamp="2")
    link, answer, seen, reads = config_entry.runtime_data, remote._handle, [], []
    hass.bus.async_listen("state_changed", callback(lambda event: seen.append(event.data["entity_id"])))

    async def handle(ws, msg):
        await answer(ws, msg)
        if msg["type"] != "config/entity_registry/list_for_display" or len(reads) == link_module.PLACEMENT_TURNS:
            return
        reads.append(True)
        if len(reads) == link_module.PLACEMENT_TURNS:
            remote.registry_entities[-1]["hb"] = True
        await remote.push_event({"action": "update", "entity_id": "switch.new", "changes": {"hidden_by": None}},
                                "entity_registry_updated")
        if len(reads) == link_module.PLACEMENT_TURNS - 1:
            remote.registry_ids["switch.new"] = "3"
            remote.registry_entities.append({"ei": "switch.new"})
            await remote.push_event({"action": "create", "entity_id": "switch.new"}, "entity_registry_updated")
            await remote.set_state("switch.new", "on")

    monkeypatch.setattr(remote, "_handle", handle)
    await remote.push_event({"action": "update", "entity_id": "switch.lamp", "changes": {}}, "entity_registry_updated")
    await wait_for(lambda: len(reads) == link_module.PLACEMENT_TURNS and not link._placement_stale)
    await _settled(hass, config_entry)
    assert "switch.new" not in seen


async def test_a_group_has_its_new_member_before_its_state(hass, remote, config_entry):
    """An automation on that state can look at the group."""
    _has(remote, switch__lamp="1", group__all=None)
    remote.states["group.all"]["attributes"]["entity_id"] = ["switch.pump"]
    await _start(hass, config_entry, remote, "switch.lamp", "group.all", prefix="")
    await _settled(hass, config_entry)
    er.async_get(hass).async_update_entity("switch.lamp", new_entity_id="switch.pump")
    await wait_for(lambda: state_of(hass, "switch.pump") == "on")
    seen = []
    hass.bus.async_listen("state_changed", callback(lambda event: event.data["entity_id"] == "switch.pump_2" and seen.append(
        hass.states.get("group.all").attributes["entity_id"])))
    remote.registry_ids["switch.pump"] = "2"
    await remote.set_state("switch.pump", "on")
    await wait_for(lambda: seen)
    assert seen[0] == ["switch.pump_2"]


async def test_held_entities_find_their_entries_at_once(hass, remote, config_entry, monkeypatch):
    """The registry is not read again for each of them."""
    await _hidden_left_out(hass, remote, config_entry, switch__pump="1", switch__lamp="2")
    link, reads, read = config_entry.runtime_data, [], registry_ids._entries_of
    monkeypatch.setattr(registry_ids, "_entries_of", lambda *args: reads.append(True) or read(*args))
    remote.available = False
    await remote.drop()
    await wait_for(lambda: state_of(hass, "switch.pump") == "unavailable")
    _has(remote, switch__pump="1", switch__lamp="2", **{f"sensor__s{i}": f"s{i}" for i in range(100)})
    answer, pushed = remote._handle, []

    async def handle(ws, msg):
        if msg["type"] == "subscribe_entities" and not pushed:  # created after the registries were read
            pushed.append(True)
            remote.registry_entities = [{"ei": source} for source in remote.states]
            await remote.push_event({"action": "create", "entity_id": "sensor.s99"}, "entity_registry_updated")
        await answer(ws, msg)

    monkeypatch.setattr(remote, "_handle", handle)
    remote.available = True
    await wait_for(lambda: state_of(hass, "sensor.s99") == "on" and not link._placement_stale)
    await _settled(hass, config_entry)
    assert len(reads) < 60


async def test_the_names_are_not_known_before_the_last_answer(hass, remote, config_entry, monkeypatch):
    """Not even when the whole list is relayed again meanwhile, for another remote."""
    go = await _back_with_one_missing(hass, remote, config_entry, monkeypatch, ["switch.b"])
    link = config_entry.runtime_data
    await wait_for(lambda: hasattr(go, "tasks") and not link._unsure)
    link.relay_again()
    await asyncio.sleep(0.1)
    assert not link._names_known
    go.set()
    await wait_for(lambda: link._names_known)


async def test_a_late_answer_does_not_hold_what_another_one_confirmed(hass, remote, config_entry, monkeypatch):
    monkeypatch.setattr(link_module, "IDENTIFY_TIMEOUT", 0.3)
    go = await _back_with_one_missing(hass, remote, config_entry, monkeypatch, ["switch.b"], in_order=False)
    _call(hass, "turn_off", ["switch.a", "switch.b"])
    await wait_for(lambda: remote.service_calls)
    assert remote.service_calls[0]["service_data"]["entity_id"] == ["switch.a"]
    go.set()
    await _settled(hass, config_entry)


async def test_actions_ask_nothing_once_the_names_are_known(hass, remote, config_entry, monkeypatch):
    go = await _back_with_one_missing(hass, remote, config_entry, monkeypatch, ["switch.b"])
    link, asked = config_entry.runtime_data, []
    await wait_for(lambda: not link._unsure)
    call = link.call
    monkeypatch.setattr(link, "call", lambda command, *args, **data: asked.append(command) or call(command, *args, **data))
    _call(hass, "turn_on", ["switch.a", "switch.b"])
    await wait_for(lambda: asked.count("config/entity_registry/get_entries") == 2)
    link._names_known = True
    for _ in range(5):
        _call(hass, "turn_off", "switch.a")
    await asyncio.sleep(0.1)
    assert (asked.count("config/entity_registry/get_entries"), remote.service_calls) == (2, []), asked
    go.set()
    await wait_for(lambda: len(remote.service_calls) == 6)
    assert [call["service"] for call in remote.service_calls] == ["turn_on"] + ["turn_off"] * 5
    assert link._turns == {}


async def test_a_native_entity_that_takes_the_name_of_a_copy(hass, remote, config_entry):
    """The remote said that this name is one of ours, before another entity had it."""
    _has(remote, switch__pump="1", switch__lamp="2")
    await _start(hass, config_entry, remote, "switch.garage_pump")
    await _settled(hass, config_entry)
    link = config_entry.runtime_data
    link._came_back["switch.new"] = True
    remote.registry_ids["switch.new"] = "3"
    await remote.push_event({"action": "create", "entity_id": "switch.new"}, "entity_registry_updated")
    await remote.set_state("switch.new", "on")
    await wait_for(lambda: state_of(hass, "switch.garage_new") == "on")


async def test_a_large_group_whose_members_come_late(hass, remote, config_entry, monkeypatch):
    """Neither the group nor the decimals of the others are looked at for each of them."""
    await _hidden_left_out(hass, remote, config_entry, switch__pump="1", switch__lamp="2")
    link, asked, checked = config_entry.runtime_data, [], []
    remote.available = False
    await remote.drop()
    await wait_for(lambda: state_of(hass, "switch.pump") == "unavailable")
    members = {f"sensor__s{i}": f"s{i}" for i in range(100)}
    _has(remote, switch__pump="1", switch__lamp="2", group__all=None, **members)
    remote.states["group.all"]["attributes"]["entity_id"] = [name.replace("__", ".") for name in members]
    find, entry, answer, pushed = link.ids.entity_id, link.ids.entry, remote._handle, []
    monkeypatch.setattr(link.ids, "entity_id", lambda source: asked.append(source) or find(source))
    monkeypatch.setattr(link.ids, "entry", lambda source: checked.append(source) or entry(source))

    async def handle(ws, msg):
        if msg["type"] == "subscribe_entities" and not pushed:
            pushed.append(True)
            remote.registry_entities = [{"ei": source} for source in remote.states]
            await remote.push_event({"action": "create", "entity_id": "sensor.s99"}, "entity_registry_updated")
        await answer(ws, msg)

    monkeypatch.setattr(remote, "_handle", handle)
    remote.available = True
    await wait_for(lambda: state_of(hass, "sensor.s99") == "on" and not link._placement_stale)
    await _settled(hass, config_entry)
    assert len(asked) < 2500
    assert len(checked) < 5000
    assert len(hass.states.get("group.all").attributes["entity_id"]) == 100


async def test_a_group_with_an_entity_of_this_instance(hass, remote, config_entry):
    """The remote relays it from here, and has it in a group: that member is the entity here."""
    er.async_get(hass).async_get_or_create("switch", "demo", "gate", suggested_object_id="gate")
    hass.states.async_set("switch.gate", "on")
    _has(remote, switch__lamp="1", group__all=None)
    remote.states["group.all"]["attributes"]["entity_id"] = ["switch.gate", "switch.lamp"]
    await _start(hass, config_entry, remote, "switch.lamp", "group.all", prefix="")
    await _settled(hass, config_entry)
    assert hass.states.get("group.all").attributes["entity_id"] == ["switch.gate", "switch.lamp"]
