"""What is relayed: domains, entities, patterns (#409), labels and areas, filtered on the remote (#410)."""
from __future__ import annotations

import asyncio
import logging

import pytest
import voluptuous as vol
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er

from custom_components.remote_homeassistant import INSTANCES_SCHEMA, async_yaml_to_config_entry
from custom_components.remote_homeassistant.connection import NoAnswer
from custom_components.remote_homeassistant.entity_filter import EntityFilter, Placed, placement

from .conftest import connection_state, setup_entry, state_of, wait_for

OLD_REMOTE = {"subscribe_entities"}  # before 2024.9: every state_changed comes, filtered on the main instance

STATES = {
    "sensor.desk_battery": {"state": "80", "attributes": {}},
    "sensor.hall_battery": {"state": "70", "attributes": {}},
    "sensor.temp": {"state": "20", "attributes": {}},
    "switch.pump": {"state": "on", "attributes": {}},
    "light.cellar": {"state": "off", "attributes": {}},
}
# switch.pump: labelled through its device, light.cellar: in the cellar through its device
REGISTRY = [
    {"ei": "sensor.desk_battery", "pl": "mqtt", "lb": ["garage"]},
    {"ei": "sensor.temp", "pl": "zha", "ai": "cellar"},
    {"ei": "switch.pump", "pl": "mqtt", "di": "pump", "hb": True},
    {"ei": "light.cellar", "pl": "switch_as_x", "di": "lamp"},
]
DEVICES = [
    {"id": "pump", "area_id": None, "labels": ["garage"]},
    {"id": "lamp", "area_id": "cellar", "labels": []},
]


def _relayed(hass):
    """Remote entities shown here, by their remote ID; not the sensors of the link itself."""
    return {s.entity_id.replace("garage_", "") for s in hass.states.async_all() if ".garage_" in s.entity_id} - {
        "sensor.connection", "sensor.data_received", "binary_sensor.connectivity"
    }


async def _setup(hass, remote, config_entry, old_remote=False, **options):
    remote.states.update({entity_id: dict(state) for entity_id, state in STATES.items()})
    remote.registry_entities, remote.devices = [dict(e) for e in REGISTRY], [dict(d) for d in DEVICES]
    if old_remote:
        remote.unknown_commands |= OLD_REMOTE
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, **options})
    await setup_entry(hass, config_entry)
    await wait_for(lambda: connection_state(hass) == "connected")  # set once the states are read


@pytest.mark.parametrize("old_remote", [False, True], ids=["filtered on the remote", "old remote"])
@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ({}, set(STATES)),
        ({"include_entities": ["sensor.*_battery"]}, {"sensor.desk_battery", "sensor.hall_battery"}),
        ({"exclude_entities": ["sensor.*_battery"]}, {"sensor.temp", "switch.pump", "light.cellar"}),
        ({"include_entities": ["sensor.*_battery", "switch.pump"], "exclude_entities": ["sensor.hall_*"]},
         {"sensor.desk_battery", "switch.pump"}),
        ({"include_entities": ["sensor.[dh]*_battery", "sensor.tem?"], "exclude_entities": ["sensor.desk_*"]},
         {"sensor.hall_battery", "sensor.temp"}),
        ({"include_domains": ["sensor"], "exclude_entities": ["sensor.temp"]}, {"sensor.desk_battery", "sensor.hall_battery"}),
        ({"include_labels": ["garage"]}, {"sensor.desk_battery", "switch.pump"}),  # the entity's label, its device's
        ({"include_areas": ["cellar"]}, {"sensor.temp", "light.cellar"}),  # the entity's area, else its device's
        ({"exclude_labels": ["garage"], "exclude_areas": ["cellar"]}, {"sensor.hall_battery"}),
        ({"include_domains": ["sensor"], "exclude_labels": ["garage"]}, {"sensor.hall_battery", "sensor.temp"}),
        ({"include_labels": ["garage"], "include_entities": ["light.cellar"], "exclude_domains": ["switch"]},
         {"sensor.desk_battery", "light.cellar"}),
        ({"include_integrations": ["mqtt"]}, {"sensor.desk_battery", "switch.pump"}),  # (#347)
        ({"exclude_integrations": [" MQTT", "zha"]}, {"sensor.hall_battery", "light.cellar"}),
        ({"exclude_hidden": True}, set(STATES) - {"switch.pump"}),  # (#219)
        ({"include_integrations": ["mqtt"], "exclude_hidden": True}, {"sensor.desk_battery"}),
        ({"include_entities": ["switch.pump", "light.cellar"], "exclude_hidden": True}, {"light.cellar"}),
        ({"exclude_hidden": False}, set(STATES)),
    ],
)
async def test_what_is_relayed(hass, remote, config_entry, old_remote, options, expected):
    """The same entities, whether the remote filters or the main instance does."""
    await _setup(hass, remote, config_entry, old_remote, **options)
    await wait_for(lambda: _relayed(hass) == expected)
    assert remote.received["get_states"] == (1 if old_remote else 0)


@pytest.mark.parametrize(
    ("options", "sent"),
    [
        ({}, {}),
        ({"include_domains": ["light"], "include_entities": ["switch.pump", "sensor.*_battery"],
          "include_labels": ["garage"], "exclude_entities": ["sensor.hall_battery"]},
         {"include": {"domains": ["light"], "entities": ["sensor.desk_battery", "switch.pump"],
                      "entity_globs": ["sensor.*_battery"]}}),  # the exclusions are applied here
        ({"exclude_domains": ["light"], "exclude_areas": ["cellar"], "exclude_entities": ["sensor.h*"]},
         {"exclude": {"domains": ["light"], "entities": ["light.cellar", "sensor.temp"], "entity_globs": ["sensor.h*"]}}),
        ({"include_entities": ["not an entity", "switch.pump"]},  # saved before 4.8 checked it: would get it refused
         {"include": {"domains": [], "entities": ["switch.pump"], "entity_globs": []}}),
    ],
)
async def test_the_filter_sent_to_the_remote(hass, remote, config_entry, options, sent):
    await _setup(hass, remote, config_entry, **options)
    assert remote.entity_filters == [sent]


@pytest.mark.parametrize("old_remote", [False, True], ids=["filtered on the remote", "old remote"])
async def test_a_new_remote_entity_matching_a_pattern_is_relayed(hass, remote, config_entry, old_remote):
    await _setup(hass, remote, config_entry, old_remote,
                 include_entities=["sensor.*_battery"], exclude_entities=["sensor.secret*"])
    await remote.set_state("sensor.secret_battery", "10")
    await remote.set_state("sensor.other", "20")
    await remote.set_state("sensor.new_battery", "70")
    await wait_for(lambda: state_of(hass, "sensor.garage_new_battery") == "70")
    assert state_of(hass, "sensor.garage_secret_battery") is None
    assert state_of(hass, "sensor.garage_other") is None


@pytest.mark.parametrize("old_remote", [False, True], ids=["filtered on the remote", "old remote"])
async def test_a_label_changed_on_the_remote_applies_without_reload(hass, remote, config_entry, old_remote):
    await _setup(hass, remote, config_entry, old_remote, include_labels=["garage"])
    await wait_for(lambda: _relayed(hass) == {"sensor.desk_battery", "switch.pump"})

    remote.registry_entities[0]["lb"] = []  # sensor.desk_battery loses it
    remote.devices[1]["labels"] = ["garage"]  # the lamp's device gets it
    await remote.push_event({"action": "update"}, "device_registry_updated")
    await remote.push_event({"action": "update"}, "entity_registry_updated")
    await wait_for(lambda: _relayed(hass) == {"switch.pump", "light.cellar"})
    assert remote.connection_count == 1
    assert remote.received["config/device_registry/list"] == 2  # the burst is read once
    if not old_remote:
        assert remote.entity_filters[-1]["include"]["entities"] == ["light.cellar", "switch.pump"]
        await remote.set_state("light.cellar", "on")
        await wait_for(lambda: state_of(hass, "light.garage_cellar") == "on")


@pytest.mark.parametrize("old_remote", [False, True], ids=["filtered on the remote", "old remote"])
async def test_a_new_entity_under_a_never_label_is_neither_relayed_nor_registered(hass, remote, config_entry, old_remote):
    """Its registry entry comes just before its first state: the label of its device must be known first (#424)."""
    await _setup(hass, remote, config_entry, old_remote, exclude_labels=["garage"])
    await wait_for(lambda: _relayed(hass) == {"sensor.hall_battery", "sensor.temp", "light.cellar"})

    remote.registry_entities.append({"ei": "switch.pump_boost", "di": "pump"})  # a new entity of the labelled device
    await remote.push_event({"action": "create", "entity_id": "switch.pump_boost"}, "entity_registry_updated")
    await remote.set_state("switch.pump_boost", "on")
    await wait_for(lambda: remote.received["config/device_registry/list"] == 2)
    await wait_for(lambda: config_entry.runtime_data._registry_task.done())
    await remote.set_state("sensor.temp", "21")  # after the refresh, in order: the new entity had its chance
    await wait_for(lambda: state_of(hass, "sensor.garage_temp") == "21")

    assert state_of(hass, "switch.garage_pump_boost") is None
    assert not [e for e in er.async_get(hass).entities.values() if e.entity_id == "switch.garage_pump_boost"]
    assert not config_entry.runtime_data._held
    if not old_remote:
        assert "switch.pump_boost" in remote.entity_filters[-1]["exclude"]["entities"]


@pytest.mark.parametrize("old_remote", [False, True], ids=["filtered on the remote", "old remote"])
async def test_a_new_entity_without_registry_entry_is_relayed_after_the_registries(hass, remote, config_entry, old_remote):
    """No registry entry, so never in the placement: it waits for the registries, then is relayed."""
    await _setup(hass, remote, config_entry, old_remote, exclude_labels=["garage"])
    remote.registry_entities[1]["lb"] = ["unrelated"]
    await remote.push_event({"action": "update"}, "entity_registry_updated")
    await remote.set_state("sensor.no_unique_id", "5")
    await remote.set_state("sensor.no_unique_id", "6")  # the latest state is the one relayed
    await wait_for(lambda: state_of(hass, "sensor.garage_no_unique_id") == "6")
    assert not config_entry.runtime_data._held


@pytest.mark.parametrize("old_remote", [False, True], ids=["filtered on the remote", "old remote"])
async def test_an_entity_hidden_or_added_on_the_remote_applies_without_reload(hass, remote, config_entry, old_remote):
    await _setup(hass, remote, config_entry, old_remote, include_integrations=["mqtt"], exclude_hidden=True)
    await wait_for(lambda: _relayed(hass) == {"sensor.desk_battery"})

    remote.registry_entities[0]["hb"] = True  # hidden
    del remote.registry_entities[2]["hb"]  # shown again
    remote.registry_entities.append({"ei": "switch.fan", "pl": "mqtt"})  # a new device
    await remote.push_event({"action": "create", "entity_id": "switch.fan"}, "entity_registry_updated")
    await remote.set_state("switch.fan", "on")
    await wait_for(lambda: _relayed(hass) == {"switch.pump", "switch.fan"})
    assert remote.connection_count == 1


async def test_a_newer_state_wins_over_a_held_one(hass, remote, config_entry):
    """Placed while the registries are read, a newer state is relayed at once: the held one must not come back."""
    await _setup(hass, remote, config_entry, old_remote=True, exclude_labels=["garage"])
    link = config_entry.runtime_data
    link._placement_stale = True
    link._relay("sensor.new", "5", {})
    assert state_of(hass, "sensor.garage_new") is None  # held
    link._placement["sensor.new"] = Placed()
    link._relay("sensor.new", "6", {})
    link._release_held()
    await wait_for(lambda: state_of(hass, "sensor.garage_new") == "6")


async def test_a_relayed_entity_does_not_wait_for_the_registries(hass, remote, config_entry):
    """Only new entities wait: one already shown keeps updating, and is not removed while the labels move."""
    await _setup(hass, remote, config_entry, exclude_labels=["garage"])
    await wait_for(lambda: state_of(hass, "sensor.garage_hall_battery") == "70")  # no registry entry on the remote
    removed = []
    hass.bus.async_listen(
        "state_changed",
        lambda event: removed.append(event.data["entity_id"]) if event.data["new_state"] is None else None,
    )
    link = config_entry.runtime_data
    remote.devices[1]["labels"] = ["garage"]  # moves light.cellar out: the remote's filter is sent again
    await remote.push_event({"action": "update"}, "device_registry_updated")
    await wait_for(lambda: link._placement_stale)
    await remote.set_state("sensor.hall_battery", "69")
    await wait_for(lambda: state_of(hass, "light.garage_cellar") is None)
    await wait_for(lambda: state_of(hass, "sensor.garage_hall_battery") == "69")
    assert removed == ["light.garage_cellar"]  # sensor.hall_battery stayed shown throughout


async def test_a_registry_change_that_moves_nothing_is_not_applied(hass, remote, config_entry):
    await _setup(hass, remote, config_entry, include_labels=["garage"])
    remote.registry_entities[1]["lb"] = ["unrelated"]
    await remote.push_event({"action": "update"}, "entity_registry_updated")
    await wait_for(lambda: remote.received["config/device_registry/list"] == 2)
    await remote.set_state("switch.pump", "off")
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "off")
    assert len(remote.entity_filters) == 1


async def test_without_label_or_area_filter_the_registries_are_not_read(hass, remote, config_entry):
    await _setup(hass, remote, config_entry, include_domains=["switch"])
    await wait_for(lambda: _relayed(hass) == {"switch.pump"})
    assert remote.received["config/entity_registry/list_for_display"] == 0
    assert remote.received["subscribe_events"] == 2  # repairs, registry changes; state_changed comes through subscribe_entities


@pytest.mark.parametrize(
    ("options", "version"), [({"include_labels": ["garage"]}, "2024.4"), ({"include_integrations": ["mqtt"]}, "2023.3")])
async def test_a_remote_that_does_not_tell_its_registry(hass, remote, config_entry, caplog, options, version):
    remote.unknown_commands = {"config/entity_registry/list_for_display"}
    await _setup(hass, remote, config_entry, include_domains=["switch"], **options)
    await wait_for(lambda: _relayed(hass) == {"switch.pump"})  # the domain still works
    assert "the label, area, integration and hidden filters match nothing" in caplog.text
    assert f"it needs Home Assistant {version} or later" in caplog.text


async def test_a_failed_registry_refresh_reconnects(hass, remote, config_entry, monkeypatch):
    """Filtered on old labels with nobody told is worse than a reconnection, which reads them again."""
    await _setup(hass, remote, config_entry, include_labels=["garage"])

    read_placement = config_entry.runtime_data._read_placement

    async def no_answer():
        # Fail one refresh, then let the replacement connection fully recover.
        monkeypatch.setattr(config_entry.runtime_data, "_read_placement", read_placement)
        raise NoAnswer("did not answer")

    monkeypatch.setattr(config_entry.runtime_data, "_read_placement", no_answer)
    await remote.push_event({"action": "update"}, "device_registry_updated")
    await wait_for(lambda: remote.connection_count == 2 and connection_state(hass) == "connected")


@pytest.mark.parametrize("old_remote", [False, True], ids=["filtered on the remote", "old remote"])
async def test_a_camera_given_an_excluded_label_stops_at_once(hass, remote, config_entry, old_remote):
    """Only the included side goes to the remote: it keeps sending the camera, which must go all the same."""
    remote.states["camera.front"] = {"state": "idle", "attributes": {"friendly_name": "Front", "access_token": "t"}}
    remote.registry_entities = [{"ei": "camera.front"}]
    if old_remote:
        remote.unknown_commands |= OLD_REMOTE
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={
        **config_entry.options, "include_domains": ["camera"], "exclude_labels": ["private"]})
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "camera.garage_front") == "idle")

    remote.registry_entities[0]["lb"] = ["private"]
    await remote.push_event({"action": "update"}, "entity_registry_updated")
    # as for a camera removed on the remote: no more entity, no more images, a restored "unavailable" state
    await wait_for(lambda: state_of(hass, "camera.garage_front") == "unavailable")
    assert hass.states.get("camera.garage_front").attributes.get("restored") is True
    assert not config_entry.runtime_data.cameras

    remote.registry_entities[0]["lb"] = []
    await remote.push_event({"action": "update"}, "entity_registry_updated")
    await wait_for(lambda: state_of(hass, "camera.garage_front") == "idle")


async def test_a_label_changed_while_the_registries_are_read_is_applied(hass, remote, config_entry, monkeypatch):
    await _setup(hass, remote, config_entry, include_labels=["garage"])
    link = config_entry.runtime_data
    read = link._read_placement
    second = []

    async def read_then_change_again():
        result = await read()
        if not second:  # the remote read its registry; the user labels another entity right after
            second.append(True)
            remote.registry_entities[1]["lb"] = ["garage"]
            await remote.push_event({"action": "update"}, "entity_registry_updated")
            await wait_for(lambda: link._registry_changes)
        return result

    monkeypatch.setattr(link, "_read_placement", read_then_change_again)
    remote.registry_entities[0]["lb"] = []
    await remote.push_event({"action": "update"}, "entity_registry_updated")
    await wait_for(lambda: _relayed(hass) == {"switch.pump", "sensor.temp"})


async def test_a_label_changed_while_connecting_is_applied_through_the_remote(hass, remote, config_entry, monkeypatch):
    """Before the states subscription, a refresh would take the way of an old remote and never resubscribe."""
    from custom_components.remote_homeassistant.connection import RemoteConnection

    subscribe = RemoteConnection._subscribe_entities

    async def change_first(self):
        if not remote.entity_filters:
            remote.registry_entities[1]["lb"] = ["garage"]
            await remote.push_event({"action": "update"}, "entity_registry_updated")
            await wait_for(lambda: self._registry_changes)
            await asyncio.sleep(0.2)  # past the refresh delay
        return await subscribe(self)

    monkeypatch.setattr(RemoteConnection, "_subscribe_entities", change_first)
    await _setup(hass, remote, config_entry, include_labels=["garage"])
    await wait_for(lambda: _relayed(hass) == {"sensor.desk_battery", "switch.pump", "sensor.temp"})
    assert remote.received["get_states"] == 0
    await remote.set_state("sensor.temp", "21")
    await wait_for(lambda: state_of(hass, "sensor.garage_temp") == "21")


async def test_a_remote_that_stops_filtering_is_reconnected(hass, remote, config_entry):
    """Unsubscribed and not subscribed again would relay nothing more, with the sensor saying connected."""
    await _setup(hass, remote, config_entry, include_labels=["garage"])
    remote.registry_entities[0]["lb"] = []
    remote.unknown_commands = {"subscribe_entities"}
    await remote.push_event({"action": "update"}, "entity_registry_updated")
    await wait_for(lambda: remote.connection_count == 2)
    await wait_for(lambda: _relayed(hass) == {"switch.pump"})  # through the way of an old remote


async def test_an_entity_it_cannot_relay_does_not_hide_the_others(hass, remote, config_entry, caplog):
    remote.states["sensor.odd"] = {"state": "1", "attributes": {"friendly_name": 12}}  # a number, from a buggy integration
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, "entity_friendly_name_prefix": "Garage "})
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "on")
    await remote.set_state("sensor.odd", "2", friendly_name=13)
    await remote.push_entities("sensor.ghost", {"c": {"sensor.ghost": {"+": {"s": "on"}}}})  # never added: ignored
    await remote.set_state("switch.pump", "off")
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "off")
    assert caplog.text.count("could not relay an entity") == 2
    assert state_of(hass, "sensor.garage_ghost") is None


async def test_changes_sent_as_differences(hass, remote, config_entry):
    """subscribe_entities sends only what changed: the main instance must rebuild the whole state."""
    remote.states["climate.hall"] = {"state": "heat", "attributes": {"temperature": 20, "preset": "home", "fan": "auto"}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "climate.garage_hall") == "heat")

    await remote.set_state("climate.hall", "heat", temperature=21, preset="home", mode="eco")
    await wait_for(lambda: hass.states.get("climate.garage_hall").attributes.get("temperature") == 21)
    attributes = dict(hass.states.get("climate.garage_hall").attributes)
    assert {key: attributes.get(key) for key in ("temperature", "preset", "mode", "fan")} == {
        "temperature": 21, "preset": "home", "mode": "eco", "fan": None,
    }
    await remote.set_state("climate.hall", "off", temperature=21, preset="home", mode="eco")
    await wait_for(lambda: state_of(hass, "climate.garage_hall") == "off")
    await remote.remove_state("climate.hall")
    await wait_for(lambda: hass.states.get("climate.garage_hall") is None)


def test_filter_rules():
    entity_filter = EntityFilter({
        "include_domains": ["light"], "include_entities": ["sensor.*_battery", "switch.pump"],
        "include_labels": ["garage"], "exclude_entities": ["light.attic"], "exclude_areas": ["cellar"],
    })
    assert entity_filter("light.desk")
    assert not entity_filter("light.attic")
    assert entity_filter("sensor.desk_battery")
    assert not entity_filter("sensor.desk_battery_level")  # a pattern matches the whole ID
    assert not entity_filter("sensor.temp")
    assert entity_filter("sensor.temp", Placed(labels=frozenset({"garage"})))
    assert not entity_filter("light.desk", Placed(area="cellar"))
    assert EntityFilter({})("anything.at_all")
    assert entity_filter.uses_registry and not EntityFilter({"include_entities": ["a.*"]}).uses_registry


def test_placement_of_entities_without_device_or_registry_entry():
    assert placement([{"ei": "a.b"}, {"ei": "c.d", "di": "gone", "lb": ["x"]}], []) == {
        "a.b": Placed(), "c.d": Placed(labels=frozenset({"x"})),
    }


def _yaml(key, value):
    return INSTANCES_SCHEMA({"host": "remote.example", "access_token": "token", key: {"entities": value}})[key]["entities"]


@pytest.mark.parametrize("key", ["include", "exclude"])
@pytest.mark.parametrize("value", [[], "sensor.TEMP", "sensor.TEMP, switch.PUMP", ["sensor.TEMP", "switch.PUMP"]])
def test_yaml_entity_ids_are_checked_as_before(key, value):
    assert _yaml(key, value) == cv.entity_ids(value)


@pytest.mark.parametrize("key", ["include", "exclude"])
@pytest.mark.parametrize("value", [None, "not_an_entity", ["sensor.invalid id"], "sensor.temp,invalid"])
def test_yaml_invalid_entity_ids(key, value):
    with pytest.raises(vol.Invalid):
        _yaml(key, value)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("sensor.*_BATTERY", ["sensor.*_battery"]),
        ("sensor.TEMP, sensor.*_battery", ["sensor.temp", "sensor.*_battery"]),
        (["sensor.[AB]*", "switch.pum?", "*.*"], ["sensor.[ab]*", "switch.pum?", "*.*"]),
    ],
)
def test_yaml_patterns(value, expected):
    assert _yaml("include", value) == expected


def test_yaml_registry_filters_become_options():
    conf = INSTANCES_SCHEMA({
        "host": "remote.example", "access_token": "token",
        "include": {"labels": "garage", "integrations": "mqtt"},
        "exclude": {"areas": ["cellar"], "entities": "sensor.*_battery", "hidden": True},
    })
    _, options = async_yaml_to_config_entry(conf)
    assert options["include_labels"] == ["garage"]
    assert options["exclude_areas"] == ["cellar"]
    assert options["include_integrations"] == ["mqtt"]
    assert options["exclude_hidden"] is True
    assert options["exclude_entities"] == ["sensor.*_battery"]


async def test_a_remote_without_labels_says_so_once(hass, remote, config_entry, caplog):
    """2023.3 to 2024.3: the registries answer, without labels; a label filter matches nothing, the log says why."""
    remote.unknown_commands = {"config/label_registry/list"}
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, "include_labels": ["garage"]})
    await setup_entry(hass, config_entry)
    await wait_for(lambda: connection_state(hass) == "connected")
    await remote.drop()
    await wait_for(lambda: remote.connection_count == 2 and connection_state(hass) == "connected")
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING and "does not tell the labels" in r.getMessage()]
    assert len(warnings) == 1


async def test_nothing_is_sent_when_the_included_integration_has_no_entity(hass, remote, config_entry):
    remote.registry_entities = [{"ei": "switch.pump", "pl": "zha"}]
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, "include_integrations": ["mqtt"]})
    await setup_entry(hass, config_entry)
    await wait_for(lambda: connection_state(hass) == "connected")
    assert config_entry.runtime_data._remote_states == {}


async def test_the_devices_are_not_read_for_the_hidden_entities(hass, remote, config_entry):
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, "exclude_hidden": True})
    await setup_entry(hass, config_entry)
    await wait_for(lambda: connection_state(hass) == "connected")
    assert remote.received["config/entity_registry/list_for_display"] == 1
    assert remote.received["config/device_registry/list"] == 0
