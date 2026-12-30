"""Diagnostics: what a bug report needs, without tokens, addresses or instance IDs."""
from __future__ import annotations

import ipaddress
import re
from collections import Counter

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_ACCESS_TOKEN, CONF_HOST
from homeassistant.helpers import entity_registry as er

from . import STATE_CONNECTED, describe_error
from .const import (CONF_ENTITY_FRIENDLY_NAME_PREFIX, CONF_ENTITY_PREFIX,
                    CONF_SERVICE_PREFIX, DOMAIN, REMOTE_ID)
from .registry_ids import GIVEN, GONE, NOTED_PREFIX, SOURCE, WAS

TO_REDACT = {CONF_ACCESS_TOKEN, CONF_HOST, NOTED_PREFIX}
# Prefixes are usually the remote's name, which is often a place or a family name.
PREFIXES = (CONF_ENTITY_PREFIX, CONF_SERVICE_PREFIX)
PRIVATE_OPTIONS = {*PREFIXES, CONF_ENTITY_FRIENDLY_NAME_PREFIX, "registry_metadata_names"}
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


def _scrub(value, prefixes):
    """Hide prefixes at the start of entity and service IDs, and IP addresses, in every string."""
    if isinstance(value, dict):
        return {key: _scrub(item, prefixes) for key, item in value.items()}
    if isinstance(value, list):
        return [_scrub(item, prefixes) for item in value]
    if not isinstance(value, str):
        return value
    for prefix in prefixes:
        value = re.sub(
            rf"(?<=\.)(?:{re.escape(prefix)})+",
            lambda match, size=len(prefix): "<prefix>" * (len(match.group()) // size),
            value,
            flags=re.IGNORECASE,
        )
    return describe_error(value, None)


async def async_get_config_entry_diagnostics(hass, entry):
    """Diagnostics of a remote instance as the main instance sees it."""
    if entry.unique_id == REMOTE_ID:
        return {"role": "remote node"}

    used = (*map(entry.options.get, PREFIXES), entry.data.get(NOTED_PREFIX))  # the one from before a change too
    prefixes = sorted({prefix for prefix in used if prefix}, key=len, reverse=True)
    diagnostics = {
        "role": "main",
        "source": entry.source,
        # Why the entry is not running, when it is not: that is when the file is needed most.
        "entry": {
            "state": entry.state.value,
            "reason": describe_error(entry.reason, entry.data[CONF_HOST]) if entry.reason else None,
            "disabled_by": entry.disabled_by,
        },
        "connection": {
            # The data of a YAML entry holds its options too until it is set up: never, when disabled.
            **async_redact_data(dict(entry.data), TO_REDACT | PRIVATE_OPTIONS),
            "host_kind": host_kind(entry.data[CONF_HOST]),
        },
        "options": async_redact_data(dict(entry.options), PRIVATE_OPTIONS),
    }
    remote = getattr(entry, "runtime_data", None)
    if remote is None:  # disabled, or its setup failed: nothing more to tell
        return _scrub(diagnostics, prefixes)

    prefix = f"{entry.unique_id[:16]}_"
    registered = [
        item
        for item in er.async_get(hass).entities.values()
        if item.platform == DOMAIN and item.unique_id.startswith(prefix)
    ]
    own = [(item, item.options.get(DOMAIN) or {}) for item in registered]
    for item, options in own:  # one that is gone keeps the prefix of then
        name = item.unique_id[len(prefix):].partition(".")[2].partition("#")[0]
        source = options.get(SOURCE, "").partition(".")[2]
        if source and name.endswith(source) and name != source:
            prefixes.append(name[:-len(source)])
    prefixes = sorted(set(prefixes), key=len, reverse=True)
    # A camera disabled in the registry, or refused by Home Assistant, is never added: no state, entity_id maybe None.
    relayed = {*remote._entities, *(camera.entity_id for camera in remote.cameras.values() if camera.hass is not None)}
    info = remote.remote_info or {}
    connected = remote.state == STATE_CONNECTED
    diagnostics |= {
        "log_name": remote.log_name,
        "remote": {
            "ha_version": info.get("ha_version"),
            "installation_type": info.get("installation_type"),
            "integration_version": info.get("integration_version", "before 4.7" if info else None),
            "checked": remote.remote_info_time,
        },
        "link": {
            "state": remote.state,
            "event_counts": dict(remote.event_counts),
            "bytes_received": dict(remote.bytes_received),
            "history": list(remote.history),
        },
        "entities": {
            # From 2024.9 the remote only sends what passes the filter (labels and areas as entity lists)
            "filtered_by_remote": remote._entities_subscription is not None,
            "sent_by_remote": len(remote._all_entity_names),
            "relayed": len(relayed),
            "relayed_by_domain": dict(Counter(entity_id.split(".")[0] for entity_id in relayed)),
            "registered": len(registered),
            # Left behind by an entity the remote no longer has, or that a filter now excludes. Home Assistant
            # gives them an "unavailable" state at startup: a missing state does not find them.
            # Only meaningful while connected: a drop removes every relayed entity.
            "registered_not_relayed": sorted(
                item.entity_id for item in registered if not item.disabled_by and item.entity_id not in relayed
            ) if connected else None,
            "registered_under_another_id": sorted(
                f"{item.unique_id[len(prefix):]} -> {item.entity_id}"
                for item in registered
                if item.entity_id != item.unique_id[len(prefix):].lower()
            ),
            # Two remotes used the same ID. Not the one from before: it can have a prefix that is no longer known here
            "changed_by_4_9": sorted(item.entity_id for item, options in own if WAS in options),
            # Its state is written under another ID, until the remote that has this one in the registry connects
            "not_settled": sorted(item.entity_id for item, options in own if SOURCE in options and not {GIVEN, GONE} & {*options}),
            "disabled": sorted(item.entity_id for item in registered if item.disabled_by),
        },
        "proxy_services": [f"{domain}.{service}" for domain, service in remote.proxy_services.registered_services],
    }
    return _scrub(diagnostics, prefixes)
