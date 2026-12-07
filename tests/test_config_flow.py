"""Adding a remote instance: from the UI, from YAML, and the remote node side."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import voluptuous as vol
from homeassistant import config_entries, data_entry_flow
from homeassistant.helpers.instance_id import async_get as async_get_instance_id
from homeassistant.setup import async_setup_component

from custom_components.remote_homeassistant import config_flow
from custom_components.remote_homeassistant.const import CONF_MAIN, CONF_REMOTE, DOMAIN, REMOTE_ID
from custom_components.remote_homeassistant.rest_api import UnsupportedVersion

from .conftest import REMOTE_UUID, TOKEN, setup_entry, wait_for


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


async def test_add_a_remote(hass, remote):
    result = await _connection_form(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], _details(remote))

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


async def test_add_a_remote_that_is_offline(hass, remote):
    details = _details(remote)
    await remote.server.close()  # nothing listens on that port any more
    result = await _connection_form(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], details)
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
    assert result["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    await wait_for(lambda: remote.connection_count == 1)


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
