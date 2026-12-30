"""What the main instance shows for each remote entity."""
from __future__ import annotations

import pytest
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

try:
    from pytest_homeassistant.common import async_mock_service
except ImportError:
    from pytest_homeassistant_custom_component.common import async_mock_service

from custom_components.remote_homeassistant import DATA_CUSTOMIZE
from custom_components.remote_homeassistant.const import DOMAIN

from .conftest import REMOTE_UUID, connection_state, setup_entry, state_of, wait_for

UNIQUE_PREFIX = REMOTE_UUID[:16]


def _entry_with_options(config_entry, hass, **options):
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, **options})
    return config_entry


async def test_prefixes_and_registry_entry(hass, remote, config_entry):
    """#396: the registry entry carries the name; Google Assistant and Assist read it there."""
    remote.states["light.desk"] = {"state": "on", "attributes": {"friendly_name": "Desk"}}
    _entry_with_options(config_entry, hass, entity_friendly_name_prefix="Garage ")
    await setup_entry(hass, config_entry)
    await wait_for(lambda: hass.states.get("light.garage_desk") is not None)

    assert hass.states.get("light.garage_desk").attributes["friendly_name"] == "Garage Desk"
    entry = er.async_get(hass).async_get("light.garage_desk")
    assert entry.platform == DOMAIN
    assert entry.unique_id == f"{UNIQUE_PREFIX}_light.garage_desk"
    assert entry.original_name == "Garage Desk"


@pytest.mark.parametrize(
    ("prefix", "members", "expected"),
    [
        ("garage_", ["light.desk", "switch.pump"], ["light.garage_desk", "switch.garage_pump"]),
        ("", ["light.desk", "switch.pump"], ["light.desk", "switch.pump"]),
        ("garage_", [], []),
        ("", [], []),
    ],
)
async def test_group_members_on_initial_import(hass, remote, config_entry, prefix, members, expected):
    """#125: group members must refer to the imported entities, including with no prefix."""
    remote.states.update(
        {
            "light.desk": {"state": "on", "attributes": {}},
            "switch.pump": {"state": "off", "attributes": {}},
            "group.room": {"state": "on", "attributes": {"entity_id": members, "friendly_name": "Room"}},
        }
    )
    _entry_with_options(config_entry, hass, entity_prefix=prefix)
    await setup_entry(hass, config_entry)
    group_id = f"group.{prefix}room"
    await wait_for(lambda: hass.states.get(group_id) is not None)

    group = hass.states.get(group_id)
    assert group.attributes["entity_id"] == expected
    assert group.attributes["friendly_name"] == "Room"
    assert all(hass.states.get(member) is not None for member in expected)
    assert members == remote.states["group.room"]["attributes"]["entity_id"]


async def test_group_members_on_state_changes(hass, remote, config_entry):
    """The websocket update path prefixes new memberships and permits empty groups."""
    remote.states["group.room"] = {"state": "on", "attributes": {"entity_id": ["light.desk"]}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "group.garage_room") == "on")

    await remote.set_state("group.room", "off", entity_id=["switch.pump", "light.desk"], friendly_name="Updated room")
    await wait_for(lambda: state_of(hass, "group.garage_room") == "off")
    group = hass.states.get("group.garage_room")
    assert group.attributes["entity_id"] == ["switch.garage_pump", "light.garage_desk"]
    assert group.attributes["friendly_name"] == "Updated room"

    await remote.set_state("group.room", "on", entity_id=[])
    await wait_for(lambda: state_of(hass, "group.garage_room") == "on")
    assert hass.states.get("group.garage_room").attributes["entity_id"] == []


@pytest.mark.parametrize("member", ["not_an_entity", 5, None])
async def test_group_member_that_is_no_entity_id_keeps_the_link(hass, remote, config_entry, member):
    """An invalid member is kept as is, and the states after its group are still relayed."""
    remote.states["group.room"] = {"state": "on", "attributes": {"entity_id": ["light.desk", member]}}
    remote.states["sensor.after"] = {"state": "1", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "sensor.garage_after") == "1")
    assert hass.states.get("group.garage_room").attributes["entity_id"] == ["light.garage_desk", member]

    await remote.set_state("group.room", "off", entity_id=[member])
    await remote.set_state("sensor.after", "2")
    await wait_for(lambda: state_of(hass, "sensor.garage_after") == "2")
    assert hass.states.get("group.garage_room").attributes["entity_id"] == [member]


async def test_group_members_are_prefixed_once_when_only_the_state_changes(hass, remote, config_entry):
    """A change that leaves the members out is applied to the remote's copy: its members get the prefix once."""
    remote.states["group.room"] = {"state": "on", "attributes": {"entity_id": ["light.desk"]}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "group.garage_room") == "on")

    await remote.set_state("group.room", "off", entity_id=["light.desk"])
    await wait_for(lambda: state_of(hass, "group.garage_room") == "off")
    await remote.set_state("group.room", "on", entity_id=["light.desk"])
    await wait_for(lambda: state_of(hass, "group.garage_room") == "on")
    assert hass.states.get("group.garage_room").attributes["entity_id"] == ["light.garage_desk"]


async def test_group_member_customization_uses_local_entity_ids(hass, remote, config_entry):
    """Local customizations already refer to local entities and must not be prefixed."""
    remote.states["group.room"] = {"state": "on", "attributes": {"entity_id": ["light.desk"]}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "group.garage_room") == "on")
    hass.data[DATA_CUSTOMIZE] = {"group.garage_room": {"entity_id": ["light.local"]}}

    await remote.set_state("group.room", "off", entity_id=["switch.pump"])
    await wait_for(lambda: state_of(hass, "group.garage_room") == "off")
    assert hass.states.get("group.garage_room").attributes["entity_id"] == ["light.local"]


async def test_entity_id_attribute_on_other_domains_is_unchanged(hass, remote, config_entry):
    """Only group memberships are rewritten; other remote attributes retain their values."""
    remote.states["sensor.reference"] = {"state": "1", "attributes": {"entity_id": ["light.desk"]}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "sensor.garage_reference") == "1")
    assert hass.states.get("sensor.garage_reference").attributes["entity_id"] == ["light.desk"]


async def test_device_page_links_to_the_remote_with_its_scheme(hass, remote, config_entry):
    """https only when the link is secure: the fixture's link is plain http."""
    await setup_entry(hass, config_entry)

    def urls():
        devices = dr.async_entries_for_config_entry(dr.async_get(hass), config_entry.entry_id)
        return [d.configuration_url for d in devices if d.configuration_url]

    await wait_for(urls)
    assert urls() == [f"http://127.0.0.1:{remote.server.port}"]


async def test_include_and_exclude(hass, remote, config_entry):
    remote.states.update(
        {
            "light.desk": {"state": "on", "attributes": {}},
            "light.porch": {"state": "on", "attributes": {}},
            "switch.pump": {"state": "on", "attributes": {}},
            "sensor.temp": {"state": "12", "attributes": {}},
            "sensor.secret": {"state": "1", "attributes": {}},
        }
    )
    _entry_with_options(
        config_entry,
        hass,
        include_domains=["light", "sensor"],
        include_entities=["switch.pump"],
        exclude_entities=["light.porch", "sensor.secret"],
    )
    await setup_entry(hass, config_entry)
    await wait_for(lambda: hass.states.get("sensor.garage_temp") is not None)

    relayed = {s.entity_id for s in hass.states.async_all() if s.entity_id.split(".")[1].startswith("garage_")}
    # the link's own sensors, named after the remote
    relayed -= {"sensor.garage_connection", "sensor.garage_data_received", "binary_sensor.garage_connectivity"}
    assert relayed == {"light.garage_desk", "switch.garage_pump", "sensor.garage_temp"}


async def test_threshold_filter(hass, remote, config_entry):
    """Spikes outside the bounds are dropped, other entities are not affected."""
    remote.states["sensor.temp"] = {"state": "12", "attributes": {"unit_of_measurement": "°C"}}
    remote.states["sensor.power"] = {"state": "900", "attributes": {"unit_of_measurement": "W"}}
    _entry_with_options(
        config_entry,
        hass,
        filter=[{"entity_id": "sensor.t*", "unit_of_measurement": "°C", "above": 50.0, "below": -30.0}],
    )
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "sensor.garage_temp") == "12")

    seen = []

    def _record(event):
        if event.data["entity_id"] == "sensor.garage_temp" and event.data["new_state"]:
            seen.append(event.data["new_state"].state)

    hass.bus.async_listen("state_changed", _record)
    for value in ("85", "-40", "13"):
        await remote.set_state("sensor.temp", value, unit_of_measurement="°C")
    await remote.set_state("sensor.power", "1200", unit_of_measurement="W")
    await wait_for(lambda: state_of(hass, "sensor.garage_power") == "1200")
    assert seen == ["13"]


async def test_threshold_filter_at_zero(hass, remote, config_entry):
    remote.states["sensor.temp"] = {"state": "12", "attributes": {}}
    remote.states["sensor.power"] = {"state": "900", "attributes": {}}
    _entry_with_options(config_entry, hass, filter=[{"entity_id": "sensor.temp", "below": 0.0}])
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "sensor.garage_temp") == "12")

    await remote.set_state("sensor.temp", "-3")
    await remote.set_state("sensor.power", "950")
    await wait_for(lambda: state_of(hass, "sensor.garage_power") == "950")
    assert state_of(hass, "sensor.garage_temp") == "12"


@pytest.mark.parametrize(
    ("picture", "expected"),
    [
        ("/api/image/1", "http://127.0.0.1:{port}/api/image/1"),
        ("https://cdn.example/1.png", "https://cdn.example/1.png"),
        (["/api/image/2", "/api/image/3"], "http://127.0.0.1:{port}/api/image/2"),  # #376
        (None, None),  # #315
        ([], None),
        ("/api/brands/integration/hacs/icon.png", "/api/brands/integration/hacs/icon.png"),  # #425
    ],
)
async def test_entity_pictures(hass, remote, config_entry, picture, expected):
    """A picture the code does not expect must not stop the entities after it (#315, #376)."""
    remote.states["person.anna"] = {"state": "home", "attributes": {"entity_picture": picture}}
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: hass.states.get("switch.garage_pump") is not None)

    expected = expected.format(port=remote.server.port) if expected else None
    assert hass.states.get("person.garage_anna").attributes.get("entity_picture") == expected

    await remote.set_state("person.anna", "away", entity_picture=picture)
    await remote.set_state("switch.pump", "off")
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "off")
    assert state_of(hass, "person.garage_anna") == "away"


async def test_entity_removed_on_the_remote_is_removed(hass, remote, config_entry):
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    remote.states["switch.fan"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: hass.states.get("switch.garage_fan") is not None)

    await remote.remove_state("switch.fan")
    await wait_for(lambda: hass.states.get("switch.garage_fan") is None)
    assert state_of(hass, "switch.garage_pump") == "on"


async def test_large_remote(hass, remote, config_entry):
    """Thousands of entities arrive in one message at each connection."""
    for i in range(3000):
        remote.states[f"sensor.s{i}"] = {"state": str(i), "attributes": {"friendly_name": f"S {i}"}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: hass.states.get("sensor.garage_s2999") is not None, timeout=30)
    assert state_of(hass, "sensor.garage_s0") == "0"


async def test_upgrade_keeps_the_entity_ids_users_have(hass, remote, config_entry):
    """Automations and dashboards use the ids 4.6 wrote to; an update must not move them.

    Registry as 4.6 leaves it: entries without config entry, one of them created
    as `_2` because a local entity held the id at the time.
    """
    registry = er.async_get(hass)
    registry.async_get_or_create("switch", DOMAIN, f"{UNIQUE_PREFIX}_switch.garage_pump", suggested_object_id="garage_pump")
    registry.async_get_or_create("switch", "demo", "local-door", suggested_object_id="garage_door")
    door = registry.async_get_or_create("switch", DOMAIN, f"{UNIQUE_PREFIX}_switch.garage_door", suggested_object_id="garage_door")
    assert door.entity_id == "switch.garage_door_2"
    registry.async_remove("switch.garage_door")  # the local entity is gone since

    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    remote.states["switch.door"] = {"state": "closed", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "switch.garage_door") == "closed")
    assert state_of(hass, "switch.garage_pump") == "on"


async def test_entity_renamed_by_the_user_gets_its_state(hass, remote, config_entry):
    """#363"""
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "on")
    er.async_get(hass).async_update_entity("switch.garage_pump", new_entity_id="switch.pool_pump")
    await wait_for(lambda: state_of(hass, "switch.pool_pump") == "on")
    assert hass.states.get("switch.garage_pump") is None

    await remote.set_state("switch.pump", "off")
    await wait_for(lambda: state_of(hass, "switch.pool_pump") == "off")
    async_mock_service(hass, "switch", "turn_on")
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.pool_pump"}, blocking=True)
    await wait_for(lambda: remote.service_calls)
    assert remote.service_calls[0]["service_data"]["entity_id"] == ["switch.pump"]


async def test_connection_sensor_is_named_after_the_remote(hass, remote, config_entry):
    """New installs: no address in the name or the entity ID, which users paste in issues."""
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "sensor.garage_connection") == "connected")
    state = hass.states.get("sensor.garage_connection")
    assert state.name == "Garage Connection"
    assert "disconnected" in state.attributes["options"]


async def test_connection_sensor_keeps_the_entry_title(hass, remote, config_entry):
    """A YAML remote's title is not the remote's name: the sensor name must not change once connected."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, title="Garage (YAML)")
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "sensor.garage_yaml_connection") == "connected")
    assert hass.states.get("sensor.garage_yaml_connection").name == "Garage (YAML) Connection"


async def test_connection_sensor_is_not_disconnected_by_a_reload(hass, remote, config_entry):
    """Saving the options reloads the entry: automations on `to: disconnected` must not fire."""
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "sensor.garage_connection") == "connected")
    states = []
    hass.bus.async_listen(
        "state_changed",
        lambda event: states.append(event.data["new_state"] and event.data["new_state"].state)
        if event.data["entity_id"] == "sensor.garage_connection" else None,
    )
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await wait_for(lambda: state_of(hass, "sensor.garage_connection") == "connected")
    assert "disconnected" not in states


async def test_upgrade_keeps_the_connection_sensor_entity_id(hass, remote, config_entry):
    """4.6 named it after the address; automations use that entity ID."""
    config_entry.add_to_hass(hass)
    er.async_get(hass).async_get_or_create(
        "sensor", DOMAIN, REMOTE_UUID, suggested_object_id="remote_connection_to_127_0_0_1_8123", config_entry=config_entry
    )
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "sensor.remote_connection_to_127_0_0_1_8123") == "connected")
    assert hass.states.get("sensor.garage_connection") is None


async def test_events_a_non_admin_token_cannot_get_are_reported(hass, remote, config_entry, caplog):
    """A token of a non-admin user: states and actions work, custom events are refused by the remote."""
    remote.admin_only_events = {"doorbell_pressed"}
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    _entry_with_options(config_entry, hass, subscribe_events=["doorbell_pressed"])
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "on")
    await wait_for(lambda: "does not send the doorbell_pressed events: Unauthorized" in caplog.text)
    await wait_for(lambda: connection_state(hass) == "connected")
    assert len(config_entry.runtime_data._subscriptions) == 3  # states, registry and repairs, not doorbell_pressed
    await remote.set_state("switch.pump", "off")
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "off")


@pytest.mark.parametrize("registered", [True, False], ids=["registry", "yaml"])
async def test_local_entity_with_the_same_id_is_left_alone(hass, remote, config_entry, caplog, registered):
    """#435: with no prefix, a relayed state must not take over a local entity with the same ID."""
    if registered:
        er.async_get(hass).async_get_or_create("input_boolean", "input_boolean", "local", suggested_object_id="test")
    hass.states.async_set("input_boolean.test", "on", {"friendly_name": "Local"})
    remote.states["input_boolean.test"] = {"state": "off", "attributes": {"friendly_name": "Remote"}}
    remote.states["switch.fan"] = {"state": "on", "attributes": {}}
    _entry_with_options(config_entry, hass, entity_prefix="")
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "switch.fan") == "on")

    await remote.set_state("input_boolean.test", "off", friendly_name="Remote")
    await remote.remove_state("switch.fan")
    await wait_for(lambda: state_of(hass, "switch.fan") is None)
    assert hass.states.get("input_boolean.test").attributes["friendly_name"] == "Local"
    assert state_of(hass, "input_boolean.test") == "on"
    assert caplog.text.count("input_boolean.test not relayed, because a local entity has that ID") == 1

    await remote.remove_state("input_boolean.test")
    await remote.set_state("switch.fan", "on")
    await wait_for(lambda: state_of(hass, "switch.fan") == "on")
    assert state_of(hass, "input_boolean.test") == "on"


async def test_prefix_with_capitals_after_a_restart(hass, remote, config_entry):
    """The remote answers once Home Assistant has started: the registry already wrote its restored states."""
    er.async_get(hass).async_get_or_create(
        "light", DOMAIN, f"{UNIQUE_PREFIX}_light.Garage_desk", suggested_object_id="garage_desk"
    )
    hass.states.async_set("light.garage_desk", "unavailable", {"restored": True})
    remote.states["light.desk"] = {"state": "on", "attributes": {}}
    _entry_with_options(config_entry, hass, entity_prefix="Garage_")
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "light.garage_desk") == "on")


@pytest.mark.parametrize(("subscribed", "expected"), [("doorbell", ["doorbell"]), ("*", ["call_service", "doorbell"])])
async def test_the_remote_only_fires_the_events_asked_for(hass, remote, config_entry, subscribed, expected):
    """A fake call_service would otherwise reach the other remotes."""
    _entry_with_options(config_entry, hass, subscribe_events=[subscribed])
    await setup_entry(hass, config_entry)
    fired = []
    for event_type in ("call_service", "doorbell"):
        hass.bus.async_listen(event_type, lambda event: fired.append(event.event_type))
    await wait_for(lambda: any(subscribed in subscriptions for subscriptions in remote._subscriptions.values()))
    subscription = next(iter(remote._subscriptions.values()))[subscribed]
    for event_type in ("call_service", "doorbell"):
        await remote.send_raw({"id": subscription, "type": "event", "event": {
            "event_type": event_type, "data": {"service_data": {}}, "context": {"id": "c1"}}})
    await wait_for(lambda: "doorbell" in fired)
    assert fired == expected
