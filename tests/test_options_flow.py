"""The options form: the only way UI users change what is relayed."""
from __future__ import annotations

from homeassistant import config_entries, data_entry_flow
from homeassistant.setup import async_setup_component

from custom_components.remote_homeassistant import connection
from custom_components.remote_homeassistant.const import CONF_REMOTE, DOMAIN

from .conftest import connection_state, setup_entry, state_of, wait_for


async def _connected(hass, remote, config_entry, **options):
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    remote.states["light.desk"] = {"state": "on", "attributes": {}}
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, **options})
    await setup_entry(hass, config_entry)
    await wait_for(lambda: connection_state(hass) == "connected")  # set once the states are read


NO_FILTER = {"include": {}, "exclude": {}}


def _fields(result, part):
    """Fields of one part (include or exclude) of the filter form: key -> selector."""
    section = next(value for key, value in result["data_schema"].schema.items() if key.schema == part)
    return {key.schema: value for key, value in section.schema.schema.items()}


def _choices(selector):
    return [option if isinstance(option, str) else option["value"] for option in selector.config["options"]]


async def test_change_the_filters(hass, remote, config_entry):
    await _connected(hass, remote, config_entry)

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["step_id"] == "init"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"entity_prefix": "garage_", "service_prefix": "garage_"}
    )
    assert result["step_id"] == "domain_entity_filters"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"include": {"include_domains": ["switch"]}, "exclude": {}}
    )
    assert result["step_id"] == "general_filters"
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["step_id"] == "events"
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert config_entry.options["include_domains"] == ["switch"]
    assert "camera_interval" not in config_entry.options  # left empty: the default

    # saving reloads the entry: the link comes back with the new filter
    await wait_for(lambda: remote.connection_count == 2)
    await remote.set_state("switch.pump", "off")
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "off")
    assert hass.states.get("light.garage_desk") is None


async def test_saved_values_the_remote_no_longer_lists_can_be_kept(hass, remote, config_entry):
    """The remote dropped a service, a domain or an entity: the user must still save the form."""
    await _connected(
        hass,
        remote,
        config_entry,
        services=["script.old_script"],
        include_domains=["vacuum"],
    )

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"entity_prefix": "garage_", "service_prefix": "garage_", "services": ["script.old_script"]},
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"include": {"include_domains": ["vacuum"]}, "exclude": {}}
    )
    assert result["step_id"] == "general_filters"
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert config_entry.options["services"] == ["script.old_script"]
    assert config_entry.options["include_domains"] == ["vacuum"]
    await wait_for(lambda: remote.connection_count == 2)  # saving reloads the entry


async def _to_step(hass, config_entry, step_id):
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    while result["step_id"] != step_id:
        defaults = {
            "init": {"entity_prefix": "garage_", "service_prefix": "garage_"},
            "domain_entity_filters": NO_FILTER,
        }.get(result["step_id"], {})
        result = await hass.config_entries.options.async_configure(result["flow_id"], defaults)
    return result


async def test_add_then_remove_a_threshold_filter(hass, remote, config_entry):
    await _connected(hass, remote, config_entry)

    result = await _to_step(hass, config_entry, "general_filters")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"entity_id": "sensor.*_temperature", "below": 0.0}
    )
    assert result["step_id"] == "general_filters"  # shown again, the new filter ticked
    label = "1. sensor.*_temperature, unit: None, above: None, below: 0.0"
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"filter": [label]})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert config_entry.options["filter"] == [
        {"entity_id": "sensor.*_temperature", "unit_of_measurement": None, "above": None, "below": 0.0}
    ]
    await wait_for(lambda: remote.connection_count == 2)  # saving reloads the entry

    result = await _to_step(hass, config_entry, "general_filters")
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"filter": []})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert config_entry.options["filter"] == []
    await wait_for(lambda: remote.connection_count == 3)


async def test_add_a_filter_to_options_saved_before(hass, remote, config_entry):
    """Saved options hold `filter: []`: the new filter must not change that list in place, or nothing is saved."""
    await _connected(hass, remote, config_entry)
    result = await _to_step(hass, config_entry, "general_filters")
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert config_entry.options["filter"] == []
    await wait_for(lambda: remote.connection_count == 2)

    result = await _to_step(hass, config_entry, "general_filters")
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"entity_id": "sensor.b", "above": 5.0})
    label = "1. sensor.b, unit: None, above: 5.0, below: None"
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"filter": [label]})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    await wait_for(lambda: remote.connection_count == 3)  # saved, and the link reloaded to apply it
    assert len(config_entry.runtime_data._filter) == 1


async def test_a_yaml_filter_without_every_key_opens(hass, remote, config_entry):
    """YAML keeps only the keys the user wrote."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, options={**config_entry.options, "filter": [{"entity_id": "sensor.*", "below": 3.0}, {"above": 9.0}]}
    )
    await _connected(hass, remote, config_entry)
    result = await _to_step(hass, config_entry, "general_filters")
    assert result["data_schema"]({})["filter"] == [
        "1. sensor.*, unit: None, above: None, below: 3.0", "2. None, unit: None, above: 9.0, below: None"
    ]


async def test_add_an_event_to_relay(hass, remote, config_entry):
    await _connected(hass, remote, config_entry)

    result = await _to_step(hass, config_entry, "events")
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"add_new_event": "zha_event"})
    assert result["step_id"] == "events"  # shown again, the new event ticked
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"subscribe_events": ["zha_event"]})
    assert result["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert config_entry.options["subscribe_events"] == ["zha_event"]

    await wait_for(lambda: remote.connection_count == 2)
    fired = []
    hass.bus.async_listen("zha_event", fired.append)
    await wait_for(lambda: any("zha_event" in subs for subs in remote._subscriptions.values()))
    await remote.push_event({"command": "on"}, "zha_event")
    await wait_for(lambda: fired)
    assert fired[0].data == {"command": "on"}


async def test_a_remote_node_has_no_options(hass):
    assert await async_setup_component(hass, "http", {})
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"type": CONF_REMOTE})
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(result["result"].entry_id)
    assert result["type"] is data_entry_flow.FlowResultType.ABORT
    assert result["reason"] == "not_supported"


async def test_options_of_an_entry_that_is_not_loaded(hass, remote, config_entry):
    """Disabled, or its setup failed: Configure explains instead of ending in an internal error."""
    await _connected(hass, remote, config_entry)
    await hass.config_entries.async_set_disabled_by(config_entry.entry_id, config_entries.ConfigEntryDisabler.USER)
    assert not hasattr(config_entry, "runtime_data")

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is data_entry_flow.FlowResultType.ABORT
    assert result["reason"] == "not_loaded"


async def test_the_form_lists_what_the_remote_has_even_when_filtered(hass, remote, config_entry):
    """#410: the remote only sends the states that pass the filter; the form must still offer the others."""
    remote.labels = {"garage": "Garage", "private": "Private"}
    remote.areas = {"cellar": "Cellar"}
    remote.registry_entities = [{"ei": "light.desk", "pl": "mqtt"}, {"ei": "switch.pump", "pl": "demo"},
                                {"ei": "switch.fan", "pl": "mqtt"}]
    await _connected(hass, remote, config_entry, include_domains=["switch"], include_entities=["sensor.*_battery"])
    assert remote.entity_filters[-1] == {
        "include": {"domains": ["switch"], "entities": [], "entity_globs": ["sensor.*_battery"]}
    }

    result = await _to_step(hass, config_entry, "domain_entity_filters")
    include, exclude = _fields(result, "include"), _fields(result, "exclude")
    assert list(include) == ["include_domains", "include_integrations", "include_labels", "include_areas", "include_entities"]
    assert list(exclude) == [
        "exclude_domains", "exclude_integrations", "exclude_labels", "exclude_areas", "exclude_entities", "exclude_hidden"]
    assert _choices(exclude["exclude_integrations"]) == ["demo", "mqtt"]
    assert "light.desk" in _choices(include["include_entities"])  # not relayed, still offered
    assert "sensor.*_battery" in _choices(include["include_entities"])
    assert _choices(include["include_domains"]) == ["light", "switch"]  # a pattern is no domain
    assert include["include_labels"].config["options"] == [
        {"value": "garage", "label": "Garage"}, {"value": "private", "label": "Private"},
    ]
    assert _choices(exclude["exclude_areas"]) == ["cellar"]


async def test_save_patterns_labels_and_areas(hass, remote, config_entry):
    remote.labels = {"garage": "Garage"}
    remote.areas = {"cellar": "Cellar"}
    await _connected(hass, remote, config_entry)
    result = await _to_step(hass, config_entry, "domain_entity_filters")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "include": {"include_labels": ["garage"], "include_entities": [" Sensor.*_Battery", "switch.pump"]},
            "exclude": {"exclude_areas": ["cellar"]},
        },
    )
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert config_entry.options["include_labels"] == ["garage"]
    assert config_entry.options["include_entities"] == ["sensor.*_battery", "switch.pump"]
    assert config_entry.options["exclude_areas"] == ["cellar"]
    await wait_for(lambda: remote.connection_count == 2)


async def test_an_entry_that_is_no_entity_nor_pattern_is_refused(hass, remote, config_entry):
    await _connected(hass, remote, config_entry)
    result = await _to_step(hass, config_entry, "domain_entity_filters")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"include": {"include_domains": ["light"]}, "exclude": {"exclude_entities": ["desk lamp"]}}
    )
    assert result["step_id"] == "domain_entity_filters"
    assert result["errors"] == {"base": "invalid_entity"}
    keys = {key.schema: key for key in result["data_schema"].schema["include"].schema.schema}
    assert keys["include_domains"].default() == ["light"]  # what was typed is kept


async def test_a_remote_without_labels_shows_no_label_field(hass, remote, config_entry):
    """Labels came with Home Assistant 2024.4, list_for_display filters with 2024.9: an older remote keeps working."""
    remote.unknown_commands = {"subscribe_entities", "config/label_registry/list"}
    await _connected(hass, remote, config_entry)
    result = await _to_step(hass, config_entry, "domain_entity_filters")
    assert list(_fields(result, "include")) == ["include_domains", "include_integrations", "include_areas", "include_entities"]


async def test_the_form_of_an_offline_remote_lists_what_it_knows(hass, remote, config_entry):
    await _connected(hass, remote, config_entry, exclude_labels=["private"])
    remote.available = False
    await remote.drop()
    await wait_for(lambda: config_entry.runtime_data._connection is None)
    result = await _to_step(hass, config_entry, "domain_entity_filters")
    include, exclude = _fields(result, "include"), _fields(result, "exclude")
    assert "include_labels" not in include  # unknown offline
    assert exclude["exclude_labels"].config["options"] == [{"value": "private", "label": "private"}]  # saved: kept


async def test_the_filter_form_as_the_browser_gets_it(hass, remote, config_entry, hass_client):
    """Serialized by Home Assistant's own API: a form it cannot serialize is an error 500 in the browser."""
    remote.labels = {"garage": "Garage"}
    await _connected(hass, remote, config_entry, include_labels=["garage"], include_entities=["sensor.*_battery"])
    assert await async_setup_component(hass, "config", {})
    client = await hass_client()
    url = "/api/config/config_entries/options/flow"
    response = await client.post(url, json={"handler": config_entry.entry_id})
    flow_id = (await response.json())["flow_id"]
    response = await client.post(f"{url}/{flow_id}", json={"entity_prefix": "garage_", "service_prefix": "garage_"})
    assert response.status == 200
    form = await response.json()
    assert form["step_id"] == "domain_entity_filters"
    include = next(field for field in form["data_schema"] if field["name"] == "include")
    assert include["type"] == "expandable"
    assert [field["name"] for field in include["schema"]] == [
        "include_domains", "include_integrations", "include_labels", "include_areas", "include_entities",
    ]
    response = await client.post(f"{url}/{flow_id}", json={"include": {"include_labels": ["garage"]}, "exclude": {}})
    assert (await response.json())["step_id"] == "general_filters"


async def test_the_form_shows_labels_and_areas_when_the_state_list_times_out(hass, remote, config_entry, monkeypatch):
    """A large remote over a slow link: the state list may time out, the label and area fields must not go with it."""
    remote.labels = {"garage": "Garage"}
    remote.areas = {"cellar": "Cellar"}
    await _connected(hass, remote, config_entry)
    monkeypatch.setattr(connection, "LIST_TIMEOUT", 0.2)
    monkeypatch.setattr(connection, "CALL_TIMEOUT", 0.2)
    remote.answer_states = False
    result = await _to_step(hass, config_entry, "domain_entity_filters")
    include = _fields(result, "include")
    assert _choices(include["include_labels"]) == ["garage"]
    assert _choices(include["include_areas"]) == ["cellar"]
    assert "switch.pump" in _choices(include["include_entities"])  # the entities seen so far


async def test_seconds_between_camera_images(hass, remote, config_entry):
    """Set on the first screen, shown again there, and cleared by leaving it empty."""
    await _connected(hass, remote, config_entry)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"entity_prefix": "garage_", "service_prefix": "garage_", "camera_interval": 30}
    )
    result = await hass.config_entries.options.async_configure(result["flow_id"], NO_FILTER)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert config_entry.options["camera_interval"] == 30

    await wait_for(lambda: remote.connection_count == 2)  # saving reloads the entry
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    field = next(key for key in result["data_schema"].schema if key.schema == "camera_interval")
    assert field.description == {"suggested_value": 30}
    hass.config_entries.options.async_abort(result["flow_id"])


async def test_metadata_settings_survive_ordinary_options_save(hass, remote, config_entry):
    await _connected(hass, remote, config_entry,
        registry_metadata_entities=["light.desk"])
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {
        "entity_prefix": "garage_", "service_prefix": "garage_"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"include": {}, "exclude": {}})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert config_entry.options["registry_metadata_entities"] == ["light.desk"]
    assert "registry_metadata_names" not in config_entry.options
    await wait_for(lambda: remote.connection_count == 2)
    await wait_for(lambda: config_entry.state is config_entries.ConfigEntryState.LOADED)


async def test_metadata_selection_takes_entity_ids_only(hass, remote, config_entry):
    """A pattern would be saved and never match: it is neither offered nor accepted."""
    await _connected(hass, remote, config_entry, include_entities=["switch.*", "light.desk"], camera_interval=30)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    def fields(result):
        return {key.schema: (key, selector) for key, selector in result["data_schema"].schema.items()}

    assert _choices(fields(result)["registry_metadata_entities"][1]) == ["light.desk", "switch.pump"]

    result = await hass.config_entries.options.async_configure(result["flow_id"], {
        "entity_prefix": "cellar_", "service_prefix": "garage_", "registry_metadata_entities": ["switch.*"]})
    assert result["step_id"] == "init"
    assert result["errors"] == {"registry_metadata_entities": "entity_id_only"}
    # What was typed is still there, including the field that was emptied
    assert fields(result)["entity_prefix"][0].description == {"suggested_value": "cellar_"}
    assert fields(result)["registry_metadata_entities"][0].default() == ["switch.*"]
    assert fields(result)["camera_interval"][0].description == {"suggested_value": None}

    result = await hass.config_entries.options.async_configure(result["flow_id"], {
        "entity_prefix": "garage_", "service_prefix": "garage_", "registry_metadata_entities": [" Switch.Pump "]})
    assert result["step_id"] == "domain_entity_filters"
    for answer in ({"include": {}, "exclude": {}}, {}, {}):
        result = await hass.config_entries.options.async_configure(result["flow_id"], answer)
    assert result["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert config_entry.options["registry_metadata_entities"] == ["switch.pump"]
    await wait_for(lambda: remote.connection_count == 2)
