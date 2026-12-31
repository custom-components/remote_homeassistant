"""Adding a remote instance: from the UI, from YAML, and the remote node side."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import attr
import pytest
import voluptuous as vol
from homeassistant import config_entries, data_entry_flow
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.instance_id import async_get as async_get_instance_id
from homeassistant.setup import async_setup_component

import custom_components.remote_homeassistant as integration
from custom_components.remote_homeassistant import config_flow, rest_api
from custom_components.remote_homeassistant.const import CONF_MAIN, CONF_REMOTE, DOMAIN, REMOTE_ID
from custom_components.remote_homeassistant.rest_api import UnsupportedVersion

from .conftest import REMOTE_UUID, TOKEN, MockConfigEntry, setup_entry, wait_for


async def _connection_form(hass):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"type": CONF_MAIN})
    assert result["step_id"] == "connection_details"
    return result


def _details(remote, token=TOKEN):
    return {
        "host": "127.0.0.1",
        "port": remote.server.port,
        "access_token": token,
        "max_message_size": 16 * 1024 * 1024,
        "secure": False,
        "verify_ssl": False,
    }


NO_FILTER = {"include": {}, "exclude": {}}


def _listener_warnings(caplog):
    """What Home Assistant says of a double reload; not asyncio, which names the listener's task when it is slow."""
    return [r for r in caplog.records if "update listener" in r.getMessage() and r.name != "asyncio"]


async def _relay_form(hass, remote):
    result = await _connection_form(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], _details(remote))
    assert result["step_id"] == "relay"
    return result


def _filter_choices(result, part):
    """Choices of one part (include or exclude) of the form: key -> values."""
    section = next(value for key, value in result["data_schema"].schema.items() if key.schema == part)
    return {
        key.schema: [option if isinstance(option, str) else option["value"] for option in selector.config["options"]]
        for key, selector in section.schema.schema.items()
    }


async def test_add_a_remote(hass, remote):
    """The second step left empty: everything is relayed, under the IDs of the remote."""
    result = await _relay_form(hass, remote)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], NO_FILTER)

    assert result["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert result["title"] == "Garage"
    assert result["result"].unique_id == REMOTE_UUID
    await wait_for(lambda: remote.connection_count == 1)


@pytest.mark.parametrize(
    ("discovery_status", "token", "error"),
    [
        (200, "wrong", "invalid_auth"),
        (404, TOKEN, "missing_endpoint"),
        (500, TOKEN, "api_problem"),
    ],
)
async def test_add_a_remote_errors(hass, remote, discovery_status, token, error):
    remote.discovery_status = discovery_status
    result = await _connection_form(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], _details(remote, token))

    assert result["type"] is data_entry_flow.FlowResultType.FORM
    assert result["errors"] == {"base": error}


async def test_prefix_and_filters_apply_from_the_first_entity(hass, remote):
    """Set in the options, they came after every entity had been created and recorded without them (#305)."""
    remote.states = {entity_id: {"state": "on", "attributes": {"friendly_name": "Remote name"}}
                     for entity_id in ("switch.pump", "light.desk", "sensor.door_battery")}
    remote.labels, remote.areas = {"private": "Private"}, {"attic": "Attic"}
    remote.registry_entities = [{"ei": "switch.pump", "pl": "mqtt"}]
    seen = set()
    hass.bus.async_listen("state_changed", lambda event: seen.add(event.data["entity_id"]))

    result = await _relay_form(hass, remote)
    assert _filter_choices(result, "include") == {
        "include_domains": ["light", "sensor", "switch"], "include_integrations": ["mqtt"], "include_labels": ["private"], "include_areas": ["attic"],
        "include_entities": ["light.desk", "sensor.door_battery", "switch.pump"]}
    answer = {"entity_prefix": "garage_", "entity_friendly_name_prefix": "Garage ",
              "include": {"include_domains": ["switch"], "include_entities": [" sensor.*_BATTERY"]}, "exclude": {}}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], answer)
    assert result["result"].options == {
        "entity_prefix": "garage_", "entity_friendly_name_prefix": "Garage ",
        "include_domains": ["switch"], "include_entities": ["sensor.*_battery"], "exclude_hidden": False}

    await wait_for(lambda: hass.states.get("switch.garage_pump") and hass.states.get("sensor.garage_door_battery"))
    await hass.async_block_till_done()
    assert hass.states.get("switch.garage_pump").attributes["friendly_name"] == "Garage Remote name"
    assert not seen & {"switch.pump", "light.desk", "sensor.door_battery", "light.garage_desk"}


async def test_a_wrong_entity_in_the_filter_keeps_what_was_entered(hass, remote):
    result = await _relay_form(hass, remote)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"entity_prefix": "garage_", "include": {"include_entities": ["the pump"]}, "exclude": {}})
    assert result["errors"] == {"base": "invalid_entity"}
    prefix = next(key for key in result["data_schema"].schema if key.schema == "entity_prefix")
    assert prefix.description == {"suggested_value": "garage_"}
    assert not hass.config_entries.async_entries(DOMAIN)

    answer = {"entity_prefix": "garage_", "include": {"include_entities": []}, "exclude": {}}  # as a list emptied by hand
    result = await hass.config_entries.flow.async_configure(result["flow_id"], answer)
    assert result["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize("trouble", ["old remote", "silent", "refused", "too big"])
async def test_a_remote_is_added_even_when_its_entities_cannot_be_listed(hass, remote, monkeypatch, trouble):
    """The choices are a help: without them, domains, entities and patterns are typed."""
    remote.states["switch.pump"] = {"state": "on", "attributes": {"note": "x" * 5000}}
    details = _details(remote)
    if trouble == "old remote":  # no labels before 2024.4
        remote.unknown_commands = {"config/label_registry/list"}
    elif trouble == "silent":
        monkeypatch.setattr(rest_api, "DISCOVERY_TIMEOUT", 0.5)
        remote.silent_commands = {"config/label_registry/list"}
    elif trouble == "refused":
        remote.websocket_token = "another"
    else:
        details["max_message_size"] = 1000
    result = await _connection_form(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], details)
    assert result["step_id"] == "relay"
    fields = _filter_choices(result, "include")
    assert set(fields) == {"include_domains", "include_integrations", "include_entities"} | {
        "old remote": {"include_areas"}, "too big": {"include_areas", "include_labels"}}.get(trouble, set())
    assert fields["include_entities"] == (["switch.pump"] if trouble == "old remote" else [])

    remote.websocket_token, remote.silent_commands = TOKEN, set()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"include": {"include_domains": ["switch"]}, "exclude": {}})
    assert result["result"].options == {"include_domains": ["switch"], "exclude_hidden": False}


async def test_a_remote_added_again_with_its_prefix_finds_its_settings(hass, remote):
    """A recent Home Assistant brings back removed entities when the same ones come again: the prefix is part of them."""
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    answer = {"entity_prefix": "garage_", **NO_FILTER}
    registry = er.async_get(hass)
    for _ in range(2):
        result = await _relay_form(hass, remote)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], answer)
        await wait_for(lambda: hass.states.get("switch.garage_pump"))
        await hass.async_block_till_done()
        name = registry.async_get("switch.garage_pump").name
        registry.async_update_entity("switch.garage_pump", name="My pump")
        assert await hass.config_entries.async_remove(result["result"].entry_id)
        await hass.async_block_till_done()
        assert registry.async_get("switch.garage_pump") is None
    restores = "name" in attr.fields_dict(er.DeletedRegistryEntry)  # 2024.12 does not
    assert name == ("My pump" if restores else None)


async def test_add_a_remote_that_is_offline(hass, remote):
    details = _details(remote)
    await remote.server.close()  # nothing listens on that port any more
    result = await _connection_form(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], details)
    assert result["errors"] == {"base": "cannot_connect"}


async def test_add_a_remote_that_never_answers(hass, remote, monkeypatch):
    """Frozen, or a half-open link (#389): the form says so instead of spinning for aiohttp's 5 minutes."""
    monkeypatch.setattr(rest_api, "DISCOVERY_TIMEOUT", 0.2)
    remote.discovery_hangs = True
    result = await _connection_form(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], _details(remote))
    assert result["errors"] == {"base": "cannot_connect"}


async def test_add_the_same_remote_twice(hass, remote, config_entry):
    await setup_entry(hass, config_entry)
    result = await _connection_form(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], _details(remote))
    assert result["type"] is data_entry_flow.FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_remote_node_serves_its_discovery_info(hass, hass_client):
    """The remote side: what the main instance reads before opening the websocket."""
    assert await async_setup_component(hass, "http", {})
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"type": CONF_REMOTE})
    assert result["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == REMOTE_ID
    await hass.async_block_till_done()

    client = await hass_client()
    response = await client.get("/api/remote_homeassistant/discovery")
    assert response.status == 200
    info = await response.json()
    assert set(info) == {"uuid", "location_name", "ha_version", "installation_type", "integration_version"}
    manifest = Path(__file__).parents[1] / "custom_components" / DOMAIN / "manifest.json"
    assert info["integration_version"] == json.loads(manifest.read_text())["version"]

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"type": CONF_REMOTE})
    assert result["reason"] == "already_configured"


async def test_yaml_configuration_is_imported(hass, remote):
    """YAML users: their options land in the config entry."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "instances": [
                    {
                        "host": "127.0.0.1",
                        "port": remote.server.port,
                        "access_token": TOKEN,
                        "entity_prefix": "garage_",
                        "include": {"domains": ["switch"]},
                        "camera_interval": 30,
                    }
                ]
            }
        },
    )
    await wait_for(lambda: hass.config_entries.async_entries(DOMAIN))
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert entry.title == "Garage (YAML)"
    assert entry.unique_id == REMOTE_UUID

    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    remote.states["light.desk"] = {"state": "on", "attributes": {}}
    await wait_for(lambda: hass.states.get("switch.garage_pump") is not None)
    assert entry.options["include_domains"] == ["switch"]
    assert entry.options["camera_interval"] == 30  # in the options, or a restart would drop it
    assert hass.states.get("light.garage_desk") is None


async def test_remote_node_entry_can_be_reloaded(hass):
    """On the far side, a failed unload means a restart nobody can do on site."""
    assert await async_setup_component(hass, "http", {})
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"type": CONF_REMOTE})
    await hass.async_block_till_done()

    entry = result["result"]
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is config_entries.ConfigEntryState.LOADED


def _zeroconf(uuid=REMOTE_UUID, url="http://garage.local:8123"):
    """What Home Assistant hands over for an instance announced on the network."""
    return SimpleNamespace(port=8123, properties={"uuid": uuid, "internal_url": url, "location_name": "Garage"})


async def test_instance_found_on_the_network_prefills_the_form(hass, remote):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_ZEROCONF}, data=_zeroconf()
    )
    assert result["step_id"] == "connection_details"
    defaults = {str(key): key.default() for key in result["data_schema"].schema if key.default is not vol.UNDEFINED}
    assert defaults["host"] == "garage.local"
    assert defaults["port"] == 8123
    assert defaults["max_message_size"] == 16 * 1024 * 1024

    result = await hass.config_entries.flow.async_configure(result["flow_id"], _details(remote))
    result = await hass.config_entries.flow.async_configure(result["flow_id"], NO_FILTER)
    assert result["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    await wait_for(lambda: remote.connection_count == 1)


@pytest.mark.parametrize("how", ["by hand", "from YAML"])
async def test_add_a_remote_already_waiting_under_discovered(hass, remote, how):
    """The main instance found the remote on the network: adding it by hand or in YAML must still work."""
    discovered = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_ZEROCONF}, data=_zeroconf()
    )
    assert discovered["step_id"] == "connection_details"
    if how == "by hand":
        result = await _relay_form(hass, remote)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], NO_FILTER)
        assert result["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    else:
        assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"instances": [
            {"host": "127.0.0.1", "port": remote.server.port, "access_token": TOKEN}]}})
        await wait_for(lambda: hass.config_entries.async_entries(DOMAIN))
    assert [entry.unique_id for entry in hass.config_entries.async_entries(DOMAIN)] == [REMOTE_UUID]
    await hass.async_block_till_done()
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)  # the discovery was ended


async def test_instance_found_on_the_network_by_an_older_announcement(hass, remote):
    """Older instances announce base_url instead of internal_url."""
    info = SimpleNamespace(
        port=443, properties={"uuid": REMOTE_UUID, "base_url": "https://garage.example.org", "location_name": "Garage"}
    )
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_ZEROCONF}, data=info)
    defaults = {str(key): key.default() for key in result["data_schema"].schema if key.default is not vol.UNDEFINED}
    assert (defaults["host"], defaults["port"], defaults["secure"]) == ("garage.example.org", 443, True)


async def test_instance_found_on_the_network_already_added(hass, remote, config_entry):
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_ZEROCONF}, data=_zeroconf()
    )
    assert result["type"] is data_entry_flow.FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_this_instance_found_on_the_network_is_not_offered(hass):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_ZEROCONF}, data=_zeroconf(uuid=await async_get_instance_id(hass))
    )
    assert result["type"] is data_entry_flow.FlowResultType.ABORT


@pytest.mark.parametrize(
    ("raised", "error"),
    [(UnsupportedVersion(), "unsupported_version"), (ValueError("boom"), "unknown")],
)
async def test_add_a_remote_other_errors(hass, remote, monkeypatch, caplog, raised, error):
    async def _fail(*args):
        raise raised

    with monkeypatch.context() as patch:  # undo() would also undo the fast waits of the autouse fixture
        patch.setattr(config_flow, "async_get_discovery_info", _fail)
        result = await _connection_form(hass)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], _details(remote))
    assert result["errors"] == {"base": error}
    if error == "unknown":
        assert "in _fail" in caplog.text  # where it was raised, to find the bug

    # the form can be sent again once the remote answers
    result = await hass.config_entries.flow.async_configure(result["flow_id"], _details(remote))
    result = await hass.config_entries.flow.async_configure(result["flow_id"], NO_FILTER)
    assert result["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    await wait_for(lambda: remote.connection_count == 1)


async def test_yaml_configuration_of_an_offline_remote_is_not_imported(hass, remote):
    remote.available = False
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_IMPORT},
        data={"host": "127.0.0.1", "port": remote.server.port, "access_token": TOKEN},
    )
    assert result["type"] is data_entry_flow.FlowResultType.ABORT
    assert result["reason"] == "import_failed"


async def test_yaml_import_failure_says_which_instance_and_why(hass, remote, caplog):
    """Three remotes in YAML, one offline at startup: the log must tell which one, and why, without its address."""
    port = remote.server.port
    await remote.server.close()  # nothing listens on its port any more
    assert await async_setup_component(
        hass, DOMAIN, {DOMAIN: {"instances": [{"host": "127.0.0.1", "port": port, "access_token": TOKEN}]}}
    )
    await hass.async_block_till_done()
    assert "import of YAML remote instance #1 failed: CannotConnect (ClientConnectorError: Cannot connect to host <ip>:" in caplog.text


async def test_first_screen_choices_are_translated(hass):
    """The two choices are keys the translations name, not English sentences."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    (selector,) = result["data_schema"].schema.values()
    assert selector.config["translation_key"] == "instance_type"
    assert selector.config["options"] == [CONF_REMOTE, CONF_MAIN]


async def test_new_token_after_the_remote_refused_the_old_one(hass, remote, config_entry, caplog):
    """The only fix used to be removing the remote and all its entities (#351)."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, data={**config_entry.data, "access_token": "revoked"})
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: hass.config_entries.flow.async_progress_by_handler(DOMAIN))
    flow = hass.config_entries.flow.async_progress_by_handler(DOMAIN)[0]
    assert flow["step_id"] == "reauth_confirm"

    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {"access_token": "still wrong"})
    assert result["errors"] == {"base": "invalid_auth"}
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {"access_token": f" {TOKEN} "})
    assert result["type"] is data_entry_flow.FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data["access_token"] == TOKEN

    await wait_for(lambda: hass.states.get("switch.garage_pump") is not None)
    await hass.async_block_till_done()
    assert remote.connection_count == 1  # reloaded once
    assert not _listener_warnings(caplog)


async def test_same_token_after_a_passing_refusal_reconnects(hass, remote, config_entry):
    """A proxy answered 401 for a moment: entering the unchanged token must still reconnect."""
    remote.discovery_status = 401
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    config_entry.add_to_hass(hass)
    await setup_entry(hass, config_entry)
    await wait_for(lambda: hass.config_entries.flow.async_progress_by_handler(DOMAIN))
    flow = hass.config_entries.flow.async_progress_by_handler(DOMAIN)[0]

    remote.discovery_status = 200
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {"access_token": TOKEN})
    assert result["reason"] == "reauth_successful"
    await wait_for(lambda: hass.states.get("switch.garage_pump") is not None)


async def test_move_a_remote_to_a_new_address(hass, remote, config_entry, caplog):
    """The remote changed IP (#265, #222): entities, options and entity IDs stay."""
    port = remote.server.port
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, data={**config_entry.data, "port": 1})  # nothing there
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)

    result = await config_entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {**_details(remote), "port": 2})
    assert result["errors"] == {"base": "cannot_connect"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], _details(remote))
    assert result["type"] is data_entry_flow.FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data["port"] == port
    assert config_entry.options["entity_prefix"] == "garage_"

    await wait_for(lambda: hass.states.get("switch.garage_pump") is not None)
    await hass.async_block_till_done()
    assert remote.connection_count == 1  # reloaded once
    assert not _listener_warnings(caplog)


async def test_reconfigure_refuses_another_instance(hass, remote, config_entry):
    """Pointing a remote at another Home Assistant would hand its entities to the wrong house."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, unique_id="f" * 32)
    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], _details(remote))
    assert result["errors"] == {"base": "wrong_instance"}


async def test_yaml_remotes_and_remote_nodes_are_not_reconfigured_from_the_ui(hass, remote):
    yaml_entry = MockConfigEntry(
        domain=DOMAIN, unique_id=REMOTE_UUID, source=config_entries.SOURCE_IMPORT, data=_details(remote)
    )
    yaml_entry.add_to_hass(hass)
    result = await yaml_entry.start_reconfigure_flow(hass)
    assert result["reason"] == "configured_in_yaml"
    result = await yaml_entry.start_reauth_flow(hass)
    assert result["reason"] == "configured_in_yaml"

    node = MockConfigEntry(domain=DOMAIN, unique_id=REMOTE_ID, data={})
    node.add_to_hass(hass)
    result = await node.start_reconfigure_flow(hass)
    assert result["reason"] == "not_supported"


async def test_reload_action_applies_the_yaml_again(hass, remote, monkeypatch):
    """YAML users change configuration.yaml, then call remote_homeassistant.reload."""
    instance = {"host": "127.0.0.1", "port": remote.server.port, "access_token": TOKEN, "entity_prefix": "garage_"}
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"instances": [instance]}})
    await wait_for(lambda: hass.config_entries.async_entries(DOMAIN))
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    await wait_for(lambda: remote.connection_count == 1)

    yaml = {}

    async def _read_yaml(hass, domain):
        return yaml

    monkeypatch.setattr(integration, "async_integration_yaml_config", _read_yaml)
    await hass.services.async_call(DOMAIN, "reload", blocking=True)  # the section was removed: nothing changes
    assert entry.options["entity_prefix"] == "garage_"

    yaml = integration.CONFIG_SCHEMA(
        {DOMAIN: {"instances": [{**instance, "entity_prefix": "shed_", "exclude": {"domains": ["light"]}}]}}
    )
    await hass.services.async_call(DOMAIN, "reload", blocking=True)
    assert entry.options["entity_prefix"] == "shed_"
    assert entry.options["exclude_domains"] == ["light"]
    await wait_for(lambda: remote.connection_count == 2)  # the entry reloads with the new options

    remote.available = False  # reload while the remote is down: logged, nothing lost
    await hass.services.async_call(DOMAIN, "reload", blocking=True)
    assert entry.options["entity_prefix"] == "shed_"
    remote.available = True


@pytest.mark.parametrize(
    ("yaml", "options"),
    [
        ({}, {}),
        (
            {"include": {"domains": ["light"]}, "exclude": {"entities": ["light.attic"]}},
            {"include_domains": ["light"], "exclude_entities": ["light.attic"]},
        ),
        (
            {"include": {"entities": ["switch.pump"]}, "exclude": {"domains": ["sensor"]}},
            {"include_entities": ["switch.pump"], "exclude_domains": ["sensor"]},
        ),
    ],
)
def test_yaml_filters_become_options(yaml, options):
    data, result = integration.async_yaml_to_config_entry({"host": "garage.lan", **yaml})
    assert (data, result) == ({"host": "garage.lan"}, options)


@pytest.mark.parametrize("how", ["start", "reload"])
async def test_yaml_does_not_replace_a_remote_added_from_the_ui(hass, remote, config_entry, monkeypatch, caplog, how):
    """Its prefix and its filters would go, and its entity IDs with them."""
    instance = {"host": "127.0.0.1", "port": remote.server.port, "access_token": TOKEN, "entity_prefix": "shed_"}
    config = integration.CONFIG_SCHEMA({DOMAIN: {"instances": [instance]}})
    config_entry.add_to_hass(hass)
    data, options = config_entry.data, config_entry.options

    async def _read_yaml(hass, domain):
        return config

    monkeypatch.setattr(integration, "async_integration_yaml_config", _read_yaml)
    assert await async_setup_component(hass, DOMAIN, config if how == "start" else {})
    if how == "reload":
        await hass.services.async_call(DOMAIN, "reload", blocking=True)
    await wait_for(lambda: "YAML remote instance #1 is ignored" in caplog.text)
    assert (config_entry.data, config_entry.options) == (data, options)
    assert hass.config_entries.async_entries(DOMAIN) == [config_entry]


async def test_yaml_reload_ignores_a_remote_without_entry(hass, remote):
    conf = {**_details(remote), "secure": False, "verify_ssl": True}
    await integration._async_update_config_entry_if_from_yaml(hass, {}, conf, 1)  # nothing to update, no error


async def test_components_to_load_are_set_up(hass, remote, config_entry, caplog):
    """`load_components`: the main instance needs the domain for the relayed actions to show."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, options={**config_entry.options, "load_components": ["input_boolean", "not a domain"]}
    )
    await setup_entry(hass, config_entry)
    await wait_for(lambda: "input_boolean" in hass.config.components)
    assert "ignoring the component 'not a domain'" in caplog.text


async def test_reconfigure_does_not_show_the_token_and_keeps_it_when_left_empty(hass, remote, config_entry):
    """Screen shares and screenshots in issues: the saved token is not shown."""
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: hass.states.get("switch.garage_pump") is not None)
    result = await config_entry.start_reconfigure_flow(hass)
    token_key = next(key for key in result["data_schema"].schema if key.schema == "access_token")
    assert token_key.default is vol.UNDEFINED
    details = {key: value for key, value in _details(remote).items() if key != "access_token"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {**details, "port": remote.server.port})
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data["access_token"] == TOKEN
    await wait_for(lambda: hass.states.get("switch.garage_pump") is not None)  # reloaded, link up
    await hass.async_block_till_done()


def test_yaml_camera_interval_capped_as_in_the_form():
    base = {"host": "garage.local", "access_token": "token"}
    assert integration.INSTANCES_SCHEMA({**base, "camera_interval": 3600})["camera_interval"] == 3600
    with pytest.raises(vol.Invalid):
        integration.INSTANCES_SCHEMA({**base, "camera_interval": 7200})
