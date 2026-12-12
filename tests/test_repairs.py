"""The remote's repairs, shown on the main instance: nobody opens the remote's own screens."""
from __future__ import annotations

from homeassistant.helpers import issue_registry as ir

from custom_components.remote_homeassistant.const import DOMAIN

from .conftest import connection_state, setup_entry, wait_for

RESTART = {
    "domain": "marketplace",
    "issue_domain": "cudy_router",  # its icon; the texts are under domain
    "issue_id": "restart_required_cudy",
    "translation_key": "restart_required",
    "translation_placeholders": {"name": "Cudy Router"},
    "severity": "warning",
    "is_fixable": True,
    "learn_more_url": None,
    "ignored": False,
}
TEXTS = {
    "component.marketplace.issues.restart_required.title": "Restart required for {name}",
    "component.marketplace.issues.restart_required.fix_flow.step.confirm_restart.description": "Restart to load {name}.",
    "component.marketplace.issues.restart_required.fix_flow.step.confirm_restart.submit": "Restart",
}


def _shown(hass) -> dict[str, ir.IssueEntry]:
    return {i.issue_id: i for i in ir.async_get(hass).issues.values() if i.domain == DOMAIN and i.active}


async def test_remote_repair_shown_here_read_only(hass, remote, config_entry):
    remote.issues = [RESTART]
    remote.issue_texts = TEXTS
    await setup_entry(hass, config_entry)
    await wait_for(lambda: _shown(hass))

    (issue,) = _shown(hass).values()
    assert issue.issue_id == f"{config_entry.entry_id}_marketplace_restart_required_cudy"
    assert issue.is_fixable is False  # a restart of the remote from here, unannounced: refused in #407
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.translation_key == "remote_issue"
    assert issue.translation_placeholders == {
        "remote": "Garage",
        "title": "Restart required for Cudy Router",
        "description": "Restart to load Cudy Router.",
        "url": f"http://127.0.0.1:{remote.server.port}/config/repairs",
    }


async def test_follows_the_remote_list(hass, remote, config_entry):
    """Added, then fixed on the remote: shown, then gone, without a reconnection."""
    await setup_entry(hass, config_entry)
    await wait_for(lambda: connection_state(hass) == "connected")
    await wait_for(lambda: remote.received["repairs/list_issues"] == 1)
    assert _shown(hass) == {}

    remote.issues = [RESTART]
    await remote.push_event({"action": "create"}, "repairs_issue_registry_updated")
    await wait_for(lambda: len(_shown(hass)) == 1)

    remote.issues = []
    await remote.push_event({"action": "remove"}, "repairs_issue_registry_updated")
    await wait_for(lambda: _shown(hass) == {})
    assert remote.connection_count == 1


async def test_ignored_unknown_and_untranslated(hass, remote, config_entry):
    remote.issues = [
        {**RESTART, "ignored": True},
        {**RESTART, "issue_id": "odd", "translation_key": "odd", "severity": "something_new",
         "is_fixable": False, "learn_more_url": "https://example.org/odd", "translation_placeholders": None},
    ]
    await setup_entry(hass, config_entry)
    await wait_for(lambda: _shown(hass))

    (issue,) = _shown(hass).values()
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.learn_more_url == "https://example.org/odd"
    assert issue.translation_placeholders["title"] == "odd"  # no text on the remote: its id
    assert issue.translation_placeholders["description"] == ""


async def test_remote_without_repairs(hass, remote, config_entry):
    """Before 2022.8: no repairs, the link works as before."""
    remote.unknown_commands = {"repairs/list_issues"}
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: connection_state(hass) == "connected")
    assert _shown(hass) == {}
    assert hass.states.get("switch.garage_pump") is not None


async def test_unload_removes_them(hass, remote, config_entry):
    remote.issues = [RESTART]
    await setup_entry(hass, config_entry)
    await wait_for(lambda: _shown(hass))

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    assert _shown(hass) == {}


async def test_link_lost_while_reading_them(hass, remote, config_entry):
    """Kept as they were: the next connection reads them again."""
    remote.issues = [RESTART]
    await setup_entry(hass, config_entry)
    await wait_for(lambda: _shown(hass))
    link = config_entry.runtime_data

    remote.available = False
    await remote.drop()
    await wait_for(lambda: connection_state(hass) != "connected")
    link._repairs_changed({"type": "event", "event": {}})
    await link._repairs_task
    assert len(_shown(hass)) == 1
