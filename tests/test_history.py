"""The history the recorder keeps follows a relayed entity from one ID to the next."""
from __future__ import annotations

import pytest
from homeassistant.const import EVENT_HOMEASSISTANT_START, EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState
from homeassistant.helpers import entity_registry as er
from sqlalchemy import text

from .conftest import state_of, wait_for
from .test_registry_ids import OTHER_UUID, _as_4_8, _has, _start, other  # noqa: F401


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(recorder_db_url, enable_custom_integrations):
    """As in conftest.py, but the database has to come before `hass`."""


@pytest.fixture(autouse=True)
def service_description_cache():
    """The one of conftest.py asks for `hass` too early."""


async def _history(hass, instance, entity_id):
    """The states the recorder has under this ID."""
    await hass.async_block_till_done()
    await hass.async_add_executor_job(instance.block_till_done)

    def read():
        with instance.get_session() as session:
            return [row[0] for row in session.execute(text(
                "select s.state from states s join states_meta m using (metadata_id) where m.entity_id = :id"
                " and s.state is not null order by s.state_id"), {"id": entity_id})]

    return await instance.async_add_executor_job(read)


@pytest.fixture
async def recorder(async_setup_recorder_instance, hass, remote):
    instance = await async_setup_recorder_instance(hass)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    await hass.async_block_till_done()
    return instance


async def test_history_follows_every_change_of_id(recorder, hass, remote, config_entry):
    _has(remote, sensor__temp="r1")
    await _start(hass, config_entry, remote, "sensor.garage_temp")
    await _start(hass, config_entry, remote, "sensor.cellar_temp", prefix="cellar_")
    assert (await _history(hass, recorder, "sensor.cellar_temp"))[0] == "on"

    await remote.remove_state("sensor.temp")
    remote.registry_ids = {"sensor.heat": "r1"}
    await remote.set_state("sensor.heat", "2")
    await wait_for(lambda: state_of(hass, "sensor.cellar_heat") == "2")
    er.async_get(hass).async_update_entity("sensor.cellar_heat", new_entity_id="sensor.mine")
    await wait_for(lambda: state_of(hass, "sensor.mine") == "2")
    history = await _history(hass, recorder, "sensor.mine")
    assert (history[0], history[-1]) == ("on", "2")
    for old in ("garage_temp", "cellar_temp", "cellar_heat"):
        assert not await _history(hass, recorder, f"sensor.{old}")


async def test_the_id_in_use_keeps_its_history(recorder, hass, remote, config_entry):
    """At the update, with a leftover on the ID (first), or the ID free (second)."""
    _as_4_8(hass, "garage_", "sensor.a", uuid=OTHER_UUID)
    _as_4_8(hass, "garage_", "sensor.a", "sensor.b")
    er.async_get(hass).async_update_entity("sensor.garage_b", new_entity_id="sensor.my_b")
    for name in "ab":
        hass.states.async_set(f"sensor.garage_{name}", "written by 4.8")
    await _history(hass, recorder, "sensor.garage_a")
    for name in "ab":
        hass.states.async_remove(f"sensor.garage_{name}")
    _has(remote, sensor__a="1", sensor__b="2")
    await _start(hass, config_entry, remote, "sensor.garage_a", "sensor.garage_b")
    for name in "ab":
        assert await _history(hass, recorder, f"sensor.garage_{name}") == ["written by 4.8", "on"]


@pytest.mark.parametrize("held", [True, False])
async def test_a_real_2_keeps_its_history(recorder, hass, remote, config_entry, other, held):  # noqa: F811
    """The line of `temp` has the ID `temp_2` uses. Another remote has `temp` (held), or nothing has it any more."""
    registry = er.async_get(hass)
    registry.async_get_or_create("sensor", "demo", "x", suggested_object_id="temp")
    _as_4_8(hass, "", "sensor.temp", "sensor.temp_2", uuid=OTHER_UUID)
    registry.async_remove("sensor.temp")
    hass.states.async_set("sensor.temp_2", "written by 4.8")
    await _history(hass, recorder, "sensor.temp_2")
    hass.states.async_remove("sensor.temp_2")
    if held:
        _as_4_8(hass, "", "sensor.temp")
        _has(remote, sensor__temp="a")
        await _start(hass, config_entry, remote, "sensor.temp", prefix="")
    _has(other, sensor__temp="1", sensor__temp_2="2")
    await _start(hass, other.entry, other, "sensor.temp_2", "sensor.temp_3" if held else "sensor.temp")
    assert await _history(hass, recorder, "sensor.temp_2") == ["written by 4.8", "on"]


async def test_history_when_the_link_starts_before_the_recorder(
        async_setup_recorder_instance, hass, remote, config_entry):
    """As at a start of Home Assistant 2024.12, whose recorder then hears of a rename after this integration."""
    hass.set_state(CoreState.not_running)
    instance = await async_setup_recorder_instance(hass)
    _has(remote, sensor__temp="r1")
    await _start(hass, config_entry, remote, "sensor.garage_temp")
    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await remote.set_state("sensor.temp", "1")
    await wait_for(lambda: state_of(hass, "sensor.garage_temp") == "1")
    assert (await _history(hass, instance, "sensor.garage_temp"))[-1] == "1"
    er.async_get(hass).async_update_entity("sensor.garage_temp", new_entity_id="sensor.mine")
    await wait_for(lambda: state_of(hass, "sensor.mine") == "1")
    assert "1" in (await _history(hass, instance, "sensor.mine"))[:-1]
    assert not await _history(hass, instance, "sensor.garage_temp")


async def test_a_prefix_changed_in_yaml_waits_for_the_end_of_the_start(
        async_setup_recorder_instance, hass, remote, config_entry):
    """Home Assistant 2024.12 moves no history before."""
    _has(remote, sensor__temp="r1")
    instance = await async_setup_recorder_instance(hass)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    await _start(hass, config_entry, remote, "sensor.garage_temp")
    await _history(hass, instance, "sensor.garage_temp")
    hass.set_state(CoreState.starting)
    await _start(hass, config_entry, remote, "sensor.garage_temp", prefix="cellar_")
    assert hass.states.get("sensor.cellar_temp") is None
    # New meanwhile: the ID it gets is still the one of the first
    await remote.set_state("sensor.old", "on")
    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await wait_for(lambda: state_of(hass, "sensor.cellar_temp") == "on")
    assert hass.states.get("sensor.garage_temp") is None
    assert (await _history(hass, instance, "sensor.cellar_temp"))[0] == "on"
