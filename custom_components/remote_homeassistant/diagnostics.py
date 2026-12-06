"""Diagnostics: what a bug report needs, without tokens, addresses or instance IDs."""
from __future__ import annotations

import ipaddress
from collections import Counter

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_ACCESS_TOKEN, CONF_HOST
from homeassistant.helpers import entity_registry as er

from .const import CONF_REMOTE_CONNECTION, DOMAIN, REMOTE_ID

TO_REDACT = {CONF_ACCESS_TOKEN, CONF_HOST}
TAILSCALE = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))


def host_kind(host: str) -> str:
    """The kind of address the main instance uses, not the address."""
    if "/" in host:
        return "url (a host name or an IP address is expected)"
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        name = host.lower().rstrip(".")
        for suffix, kind in ((".ts.net", "tailscale name"), (".ui.nabu.casa", "nabu casa address"), (".local", "mdns name")):
            if name.endswith(suffix):
                return kind
        return "localhost" if name == "localhost" else "host name"
    if any(ip in network for network in TAILSCALE):
        return "tailscale or carrier-grade nat ip"
    if ip.is_loopback:
        return "loopback ip"
    if ip.is_private:
        return "private ip"
    return "public ip"


async def async_get_config_entry_diagnostics(hass, entry):
    """Diagnostics of a remote instance as the main instance sees it."""
    if entry.unique_id == REMOTE_ID:
        return {"role": "remote node"}

    remote = hass.data[DOMAIN][entry.entry_id][CONF_REMOTE_CONNECTION]
    prefix = f"{entry.unique_id[:16]}_"
    registered = [
        item
        for item in er.async_get(hass).entities.values()
        if item.platform == DOMAIN and item.unique_id.startswith(prefix)
    ]
    info = remote.remote_info or {}
    return {
        "role": "main",
        "source": entry.source,
        "connection": {
            **async_redact_data(dict(entry.data), TO_REDACT),
            "host_kind": host_kind(entry.data[CONF_HOST]),
        },
        "options": dict(entry.options),
        "remote": {
            "ha_version": info.get("ha_version"),
            "installation_type": info.get("installation_type"),
            "integration_version": info.get("integration_version", "before 4.7" if info else None),
        },
        "link": {
            "state": remote.state,
            "event_counts": dict(remote.event_counts),
            "history": list(remote.history),
        },
        "entities": {
            "seen_on_remote": len(remote._all_entity_names),
            "relayed": len(remote._entities),
            "relayed_by_domain": dict(Counter(entity_id.split(".")[0] for entity_id in remote._entities)),
            "registered": len(registered),
            "registered_without_state": sorted(
                item.entity_id for item in registered if hass.states.get(item.entity_id) is None
            ),
            "registered_under_another_id": sorted(
                f"{item.unique_id[len(prefix):]} -> {item.entity_id}"
                for item in registered
                if item.entity_id != item.unique_id[len(prefix):]
            ),
            "disabled": sorted(item.entity_id for item in registered if item.disabled_by),
        },
        "proxy_services": [f"{domain}.{service}" for domain, service in remote.proxy_services.registered_services],
    }
