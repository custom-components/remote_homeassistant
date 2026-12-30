"""What users attach to a bug report: precise, and safe to post in public."""
from __future__ import annotations

import json
import logging

import aiohttp
import pytest
from datetime import timedelta

from homeassistant import config_entries
from homeassistant.components import camera
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

try:
    from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed, async_mock_service
except ImportError:
    from pytest_homeassistant_custom_component.common import (MockConfigEntry, async_fire_time_changed,
                                                              async_mock_service)

from custom_components.remote_homeassistant import describe_error
from custom_components.remote_homeassistant.const import DOMAIN, REMOTE_ID
from custom_components.remote_homeassistant.diagnostics import (
    async_get_config_entry_diagnostics,
    host_kind,
)

from .conftest import REMOTE_UUID, TOKEN, cancel_retry_loops, connection_state, setup_entry, state_of, wait_for

# The remote's title and prefixes are "Garage" / "garage_": a place name, like a family name would be.
PRIVATE = ("127.0.0.1", TOKEN.lower(), REMOTE_UUID, REMOTE_UUID[:16], "garage")


def _leaks(text):
    return [value for value in PRIVATE if value in text.lower()]


def _our_logs(caplog):
    records = [r for r in caplog.records if r.name.startswith("custom_components.remote_homeassistant")]
    return "\n".join(logging.Formatter().format(r) for r in records)


def _remote(hass, config_entry):
    return config_entry.runtime_data


async def _diagnostics(hass, config_entry):
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    assert not _leaks(json.dumps(diagnostics))  # what Home Assistant writes to the file
    return diagnostics


async def test_diagnostics_of_a_connected_remote(hass, remote, config_entry):
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    remote.states["light.desk"] = {"state": "on", "attributes": {}}
    remote.services = {"script": {"restart": {}}}
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, "services": ["script.restart"]})
    await setup_entry(hass, config_entry)
    await wait_for(lambda: hass.services.has_service("script", "garage_restart") and state_of(hass, "light.garage_desk"))
    await remote.drop()  # services are registered again at each connection
    await wait_for(lambda: remote.connection_count == 2 and connection_state(hass) == "connected")  # states read

    diagnostics = await _diagnostics(hass, config_entry)
    assert diagnostics["log_name"] == f"remote {config_entry.entry_id[-6:]}"
    assert diagnostics["entry"] == {"state": "loaded", "reason": None, "disabled_by": None}
    assert diagnostics["connection"]["host"] == "**REDACTED**"
    assert diagnostics["connection"]["host_kind"] == "loopback ip"
    assert diagnostics["options"]["entity_prefix"] == "**REDACTED**"
    assert diagnostics["remote"] == {
        "ha_version": "2024.1.0",
        "installation_type": "Home Assistant OS",
        "integration_version": "before 4.7",
        "checked": diagnostics["remote"]["checked"],
    }
    assert diagnostics["remote"]["checked"].endswith("+00:00")
    assert diagnostics["link"]["state"] == "connected"
    assert diagnostics["entities"]["relayed_by_domain"] == {"switch": 1, "light": 1}
    assert diagnostics["entities"]["registered_not_relayed"] == []
    assert diagnostics["proxy_services"] == ["script.<prefix>restart"]

    await remote.remove_state("light.desk")
    await wait_for(lambda: state_of(hass, "light.garage_desk") is None)
    entities = (await _diagnostics(hass, config_entry))["entities"]
    assert (entities["sent_by_remote"], entities["relayed"], entities["filtered_by_remote"]) == (1, 1, True)


async def test_diagnostics_tell_why_the_link_dropped(hass, remote, config_entry):
    remote.discovery_status = 403  # a ban or a proxy rule, not a wrong token
    remote.integration_version = "4.7.0"
    await setup_entry(hass, config_entry)
    await wait_for(lambda: remote.discovery_count >= 2)
    remote.discovery_status = 200
    await wait_for(lambda: connection_state(hass) == "connected")
    await remote.drop()
    await wait_for(lambda: remote.connection_count == 2 and connection_state(hass) == "connected")

    diagnostics = await _diagnostics(hass, config_entry)
    history = diagnostics["link"]["history"]
    assert history[0] == {"time": history[0]["time"], "event": "discovery_failed", "detail": "InvalidAuth: HTTP 403"}
    assert [item["event"] for item in history[-3:]] == ["connected", "disconnected", "connected"]
    assert history[-2]["detail"] == "close, code 1000"
    assert diagnostics["link"]["event_counts"]["connected"] == 2
    assert diagnostics["remote"]["integration_version"] == "4.7.0"


async def test_unreachable_remote_is_described_without_its_address(hass, remote, config_entry, caplog):
    await remote.server.close()
    await setup_entry(hass, config_entry)
    connection = _remote(hass, config_entry)
    await wait_for(lambda: connection.event_counts["discovery_failed"] >= 2)
    try:
        diagnostics = await _diagnostics(hass, config_entry)
        assert diagnostics["entities"]["registered_not_relayed"] is None  # nothing to compare while down
        assert "<host>" in diagnostics["link"]["history"][0]["detail"]
        logs = _our_logs(caplog)
        assert f"failed to connect to {connection.log_name}: " in logs
        assert not _leaks(logs)
    finally:
        await cancel_retry_loops()


async def test_an_unexpected_websocket_error_does_not_kill_the_link(hass, remote, config_entry):
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "on")

    connection = _remote(hass, config_entry)._connection
    receive = connection.receive
    errors = [aiohttp.WSMessage(aiohttp.WSMsgType.ERROR, RuntimeError("boom"), None)]

    async def _receive(*args, **kwargs):
        if not errors:
            return await receive(*args, **kwargs)
        await connection.close()  # aiohttp closes the socket before handing out an ERROR message
        return errors.pop()

    connection.receive = _receive
    await remote.set_state("switch.pump", "off")  # wakes the pending receive; the next one fails
    await wait_for(lambda: remote.connection_count == 2 and connection_state(hass) == "connected")
    history = (await _diagnostics(hass, config_entry))["link"]["history"]
    assert {"event": "disconnected", "detail": "RuntimeError: boom"}.items() <= history[1].items()


async def test_diagnostics_show_entities_under_another_id(hass, remote, config_entry):
    """What #363 and the `_2` reports need, without asking the user for screenshots."""
    registry = er.async_get(hass)
    registry.async_get_or_create("switch", DOMAIN, f"{REMOTE_UUID[:16]}_switch.garage_pump", suggested_object_id="garage_pump")
    registry.async_get_or_create(
        "switch", DOMAIN, f"{REMOTE_UUID[:16]}_switch.garage_old", suggested_object_id="garage_old",
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    # Gone from the remote: Home Assistant writes this state at startup for every registry entry left behind.
    registry.async_get_or_create("sensor", DOMAIN, f"{REMOTE_UUID[:16]}_sensor.garage_gone", suggested_object_id="garage_gone")
    hass.states.async_set("sensor.garage_gone", "unavailable", {"restored": True})
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: connection_state(hass) == "connected")  # what is not relayed is only told then
    registry.async_update_entity("switch.garage_pump", new_entity_id="switch.pool_pump")
    await hass.async_block_till_done()

    entities = (await _diagnostics(hass, config_entry))["entities"]
    assert entities["registered_under_another_id"] == ["switch.<prefix>pump -> switch.pool_pump"]
    # The disabled one is not relayed by choice.
    assert entities["registered_not_relayed"] == ["sensor.<prefix>gone"]
    assert entities["disabled"] == ["switch.<prefix>old"]


async def test_diagnostics_of_an_entry_that_is_not_loaded(hass, remote, config_entry):
    """Disabled, or its setup failed: the download must not fail when the file is needed most."""
    await setup_entry(hass, config_entry)
    await hass.config_entries.async_set_disabled_by(config_entry.entry_id, config_entries.ConfigEntryDisabler.USER)

    diagnostics = await _diagnostics(hass, config_entry)
    assert diagnostics["entry"] == {"state": "not_loaded", "reason": None, "disabled_by": "user"}
    assert diagnostics["connection"]["host_kind"] == "loopback ip"
    assert diagnostics["options"]["entity_prefix"] == "**REDACTED**"
    assert "link" not in diagnostics


async def test_diagnostics_of_a_disabled_yaml_entry(hass, remote, config_entry):
    """The import puts the YAML options back in the entry's data at each start; only a setup moves them out."""
    options = {**config_entry.options, "entity_friendly_name_prefix": "Garage "}
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=REMOTE_UUID, source=config_entries.SOURCE_IMPORT,
        disabled_by=config_entries.ConfigEntryDisabler.USER, data={**config_entry.data, "options": options},
    )
    entry.add_to_hass(hass)
    diagnostics = await _diagnostics(hass, entry)
    assert set(diagnostics["connection"]["options"].values()) == {"**REDACTED**"}


async def test_remote_node_diagnostics(hass):
    entry = MockConfigEntry(domain=DOMAIN, unique_id=REMOTE_ID, data={})
    assert await async_get_config_entry_diagnostics(hass, entry) == {"role": "remote node"}


async def test_logs_hold_no_address_token_location_or_code(hass, remote, config_entry, caplog):
    """Users paste their logs in public issues, often with debug logging on."""
    caplog.set_level(logging.DEBUG, logger="custom_components.remote_homeassistant")
    remote.states["person.anna"] = {"state": "home", "attributes": {"latitude": 48.85661, "longitude": 2.35222}}
    remote.states["alarm_control_panel.house"] = {"state": "armed_away", "attributes": {}}
    remote.states["binary_sensor.192_168_1_10"] = {"state": "on", "attributes": {}}  # a ping entity
    await setup_entry(hass, config_entry)
    await wait_for(lambda: hass.states.get("alarm_control_panel.garage_house") is not None)

    async_mock_service(hass, "alarm_control_panel", "alarm_disarm")
    await hass.services.async_call(
        "alarm_control_panel", "alarm_disarm", {"entity_id": "alarm_control_panel.garage_house", "code": "4321"}, blocking=True
    )
    await wait_for(lambda: remote.service_calls)
    await remote.set_state("person.anna", "away", latitude=48.86000, longitude=2.35000)
    await remote.set_state("binary_sensor.192_168_1_10", "off")
    remote.available = False
    await remote.drop()
    await wait_for(lambda: remote.discovery_count >= 3)
    remote.available = True
    await wait_for(lambda: remote.connection_count == 2)

    text = _our_logs(caplog)
    assert "received event states +0 person.anna" in text  # debug was on
    assert f"failed to fetch instance info from {_remote(hass, config_entry).log_name}: ApiProblem: HTTP 503" in text
    assert not _leaks(text)
    assert "forward alarm_control_panel.alarm_disarm to alarm_control_panel.house" in text
    assert not [value for value in ("48.85", "4321", "192_168_1_10") if value in text]


async def test_debug_logging_turned_on_while_connected(hass, remote, config_entry, caplog):
    """Users turn it on from the integration page once the problem shows, not before setup."""
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "on")

    caplog.set_level(logging.DEBUG, logger="custom_components.remote_homeassistant")
    await remote.set_state("switch.pump", "off")
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "off")
    assert "received event states +0 switch.pump" in _our_logs(caplog)


async def test_add_a_remote_answering_html_logs_no_address(hass, remote, caplog):
    """A login page or a proxy answers instead of Home Assistant."""
    remote.answer_html = True
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"type": "main"})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"host": "127.0.0.1", "port": remote.server.port, "access_token": TOKEN, "max_message_size": 1024, "secure": False, "verify_ssl": False},
    )
    assert result["errors"] == {"base": "api_problem"}
    assert not _leaks(_our_logs(caplog))


@pytest.mark.parametrize(
    ("error", "host", "expected"),
    [
        (
            OSError("Cannot connect to host 100.64.1.2:8123 ssl:default [Connect call failed ('100.64.1.2', 8123)]"),
            "garage.example.org",
            "OSError: Cannot connect to host <ip>:8123 ssl:default [Connect call failed ('<ip>', 8123)]",
        ),
        (OSError("Cannot connect to host myhome.duckdns.org:443"), "Myhome.duckdns.org", "OSError: Cannot connect to host <host>:443"),
        (OSError("url='wss://xn--bcher-kva.example/api'"), "bücher.example", "OSError: url='wss://<host>/api'"),
        (OSError("Cannot connect to host xn--fa-hia.invalid:8123"), "faß.invalid", "OSError: Cannot connect to host <host>:8123"),
        (OSError("WSServerHandshakeError from ha:8123"), "ha", "OSError: WSServerHandshakeError from <host>:8123"),
        (  # a login portal on another name: aiohttp followed the redirect
            OSError("200, url='http://auth.example.org:8123/?rd=http://ha.example.org:8123/api'"),
            "ha.example.org",
            "OSError: 200, url='http://<host>:8123/?rd=http://<host>:8123/api'",
        ),
        (OSError("Cannot connect to host www.example.org:443"), "example.org", "OSError: Cannot connect to host <host>:443"),
        (  # a bare name: quoted by the SSL errors, and hyphenated names are no word of a sentence
            OSError("certificate is not valid for 'nas-dupont'"), "nas-dupont", "OSError: certificate is not valid for '<host>'",
        ),
        (OSError("certificate is not valid for 'nas-dupont'. Retry nas-dupont"), "NAS-Dupont", "OSError: certificate is not valid for '<host>'. Retry <host>"),
        (OSError("hostname 'nas' doesn't match"), "nas", "OSError: hostname '<host>' doesn't match"),
        ("sensor.ha is on", "ha", "sensor.ha is on"),
        (OSError("Server disconnected"), "server", "OSError: Server disconnected"),
        ("SSL routines::certificate verify failed", None, "SSL routines::certificate verify failed"),
        (OSError("Connection refused by peer:192.168.1.10"), None, "OSError: Connection refused by peer:<ip>"),
        ("switch.shelly1_192_168_1_55", None, "switch.shelly1_<ip>"),
        (aiohttp.WSServerHandshakeError(None, (), status=403), "ha", "WSServerHandshakeError"),  # str() raises
        (OSError("No route to fd7a:115c:a1e0::1 at 12:30:45."), None, "OSError: No route to <ip> at 12:30:45."),
        (OSError("Version 2026.12.1 refused 10.0.0.2."), None, "OSError: Version 2026.12.1 refused <ip>."),
        ("host_192.168.1.10 and ip192.168.1.10", None, "host_<ip> and ip192.168.1.10"),  # "_" is no part of a word here
        ("binary_sensor.192_168_1_10 and sensor.s1_2", None, "binary_sensor.<ip> and sensor.s1_2"),
        (TimeoutError(), None, "TimeoutError"),
        ("close, code 1006", None, "close, code 1006"),
    ],
)
def test_errors_are_described_without_addresses(error, host, expected):
    assert describe_error(error, host) == expected


def test_describing_an_error_whose_causes_loop_does_not_raise():
    first, second = OSError("first"), ValueError("second")
    first.__cause__, second.__cause__ = second, first
    assert describe_error(first, None) == "OSError: first (ValueError: second)"


@pytest.mark.parametrize(
    ("host", "kind"),
    [
        ("192.168.1.20", "private ip"),
        ("100.101.102.103", "tailscale or carrier-grade nat ip"),
        ("fd7a:115c:a1e0::1", "tailscale or carrier-grade nat ip"),
        ("garage.tail1234.ts.net", "tailscale name"),
        ("abcdef.ui.nabu.casa", "nabu casa address"),
        ("homeassistant.local", "mdns name"),
        ("ha.example.org", "host name"),
        ("82.64.1.2", "public ip"),
        ("http://192.168.1.20:8123", "url (a host name or an IP address is expected)"),
    ],
)
def test_host_kind(host, kind):
    assert host_kind(host) == kind


async def test_data_received_through_the_link(hass, remote, config_entry):
    """On a metered link (4G), what the remote sent: its messages and the camera images, in a sensor."""
    remote.states["switch.pump"] = {"state": "on", "attributes": {"friendly_name": "Pompe à chaleur"}}
    remote.states["camera.porch"] = {"state": "idle", "attributes": {"friendly_name": "Porch"}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "camera.garage_porch") == "idle" and connection_state(hass) == "connected")
    received = _remote(hass, config_entry).bytes_received
    assert received["messages"] > len("Pompe à chaleur")  # the states came through the link
    assert received["camera_images"] == 0  # nobody looked yet

    await camera.async_get_image(hass, "camera.garage_porch")
    assert received["camera_images"] == len(b"jpeg of camera.porch")

    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("sensor", DOMAIN, f"{REMOTE_UUID}_data_received")
    entry = registry.async_get(entity_id)
    assert entry.entity_category == "diagnostic"
    connection = registry.async_get(registry.async_get_entity_id("sensor", DOMAIN, REMOTE_UUID))
    assert entry.device_id == connection.device_id  # on the remote's device, next to the connection sensor
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=2))
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.attributes["unit_of_measurement"] == "MB"
    assert state.attributes["state_class"] == "total_increasing"
    assert 0 < float(state.state) <= received.total() / 1e6  # read at the last poll: a message may have come since

    diagnostics = await _diagnostics(hass, config_entry)
    assert diagnostics["link"]["bytes_received"] == dict(received)
