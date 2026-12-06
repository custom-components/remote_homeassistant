"""What users attach to a bug report: precise, and safe to post in public."""
from __future__ import annotations

import json
import logging

import pytest
from homeassistant.helpers import entity_registry as er

try:
    from pytest_homeassistant.common import MockConfigEntry, async_mock_service
except ImportError:
    from pytest_homeassistant_custom_component.common import MockConfigEntry, async_mock_service

from custom_components.remote_homeassistant import describe_error
from custom_components.remote_homeassistant.const import DOMAIN, REMOTE_ID
from custom_components.remote_homeassistant.diagnostics import (
    async_get_config_entry_diagnostics,
    host_kind,
)

from .conftest import REMOTE_UUID, TOKEN, connection_state, setup_entry, state_of, wait_for

PRIVATE = ("127.0.0.1", TOKEN, REMOTE_UUID, REMOTE_UUID[:16], "Garage")


async def _diagnostics(hass, config_entry):
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    text = json.dumps(diagnostics)  # what Home Assistant writes to the file
    assert not [value for value in PRIVATE if value in text]
    return diagnostics


async def test_diagnostics_of_a_connected_remote(hass, remote, config_entry):
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    remote.states["light.desk"] = {"state": "on", "attributes": {}}
    remote.services = {"script": {"restart": {}}}
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, "services": ["script.restart"]})
    await setup_entry(hass, config_entry)
    await wait_for(lambda: hass.services.has_service("script", "garage_restart") and state_of(hass, "light.garage_desk"))

    diagnostics = await _diagnostics(hass, config_entry)
    assert diagnostics["connection"]["host"] == "**REDACTED**"
    assert diagnostics["connection"]["host_kind"] == "loopback ip"
    assert diagnostics["remote"] == {
        "ha_version": "2024.1.0",
        "installation_type": "Home Assistant OS",
        "integration_version": "before 4.7",
    }
    assert diagnostics["link"]["state"] == "connected"
    assert [item["event"] for item in diagnostics["link"]["history"]] == ["connected"]
    assert diagnostics["entities"]["relayed_by_domain"] == {"switch": 1, "light": 1}
    assert diagnostics["proxy_services"] == ["script.garage_restart"]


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


async def test_diagnostics_show_entities_under_another_id(hass, remote, config_entry):
    """What #363 and the `_2` reports need, without asking the user for screenshots."""
    registry = er.async_get(hass)
    registry.async_get_or_create("switch", DOMAIN, f"{REMOTE_UUID[:16]}_switch.garage_pump", suggested_object_id="garage_pump")
    registry.async_update_entity("switch.garage_pump", new_entity_id="switch.pool_pump")
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: hass.states.get("switch.garage_pump") is not None)

    entities = (await _diagnostics(hass, config_entry))["entities"]
    assert entities["registered_under_another_id"] == ["switch.garage_pump -> switch.pool_pump"]
    assert entities["registered_without_state"] == ["switch.pool_pump"]


async def test_remote_node_diagnostics(hass):
    entry = MockConfigEntry(domain=DOMAIN, unique_id=REMOTE_ID, data={})
    assert await async_get_config_entry_diagnostics(hass, entry) == {"role": "remote node"}


async def test_logs_hold_no_address_token_location_or_code(hass, remote, config_entry, caplog):
    """Users paste their logs in public issues, often with debug logging on."""
    caplog.set_level(logging.DEBUG, logger="custom_components.remote_homeassistant")
    remote.states["person.anna"] = {"state": "home", "attributes": {"latitude": 48.85661, "longitude": 2.35222}}
    remote.states["alarm_control_panel.house"] = {"state": "armed_away", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: hass.states.get("alarm_control_panel.garage_house") is not None)

    async_mock_service(hass, "alarm_control_panel", "alarm_disarm")
    await hass.services.async_call(
        "alarm_control_panel", "alarm_disarm", {"entity_id": "alarm_control_panel.garage_house", "code": "4321"}, blocking=True
    )
    await wait_for(lambda: remote.service_calls)
    await remote.set_state("person.anna", "away", latitude=48.86000, longitude=2.35000)
    remote.available = False
    await remote.drop()
    await wait_for(lambda: remote.discovery_count >= 3)
    remote.available = True
    await wait_for(lambda: remote.connection_count == 2)

    ours = [r for r in caplog.records if r.name.startswith("custom_components.remote_homeassistant")]
    text = "\n".join(logging.Formatter().format(r) for r in ours)
    assert "received event state_changed person.anna" in text  # debug was on
    assert "failed to fetch instance info from Garage: ApiProblem: HTTP 503" in text
    assert not [value for value in ("127.0.0.1", TOKEN, REMOTE_UUID, "48.85", "4321") if value in text]


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            OSError("Cannot connect to host 100.64.1.2:8123 ssl:default [Connect call failed ('100.64.1.2', 8123)]"),
            "OSError: Cannot connect to host <ip>:8123 ssl:default [Connect call failed ('<ip>', 8123)]",
        ),
        (OSError("[Errno -2] Name does not resolve: garage.example.org"), "OSError: [Errno -2] Name does not resolve: <host>"),
        (OSError("No route to fd7a:115c:a1e0::1 at 12:30:45."), "OSError: No route to <ip> at 12:30:45."),
        (OSError("Version 2026.12.1 refused 10.0.0.2."), "OSError: Version 2026.12.1 refused <ip>."),
        (TimeoutError(), "TimeoutError"),
        ("close, code 1006", "close, code 1006"),
    ],
)
def test_errors_are_described_without_addresses(error, expected):
    assert describe_error(error, "garage.example.org") == expected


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
