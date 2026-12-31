"""The remote's repairs, shown on the main instance: nobody opens the remote's own screens."""
from __future__ import annotations

import pytest
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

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


async def test_remote_repair_shown_here(hass, remote, config_entry):
    remote.issues = [RESTART]
    remote.issue_texts = TEXTS
    await setup_entry(hass, config_entry)
    await wait_for(lambda: _shown(hass))

    (issue,) = _shown(hass).values()
    assert issue.issue_id == f"{config_entry.entry_id}_marketplace_restart_required_cudy"
    assert issue.is_fixable is True  # fixed on the remote, after a confirmation here
    assert issue.data == {"entry_id": config_entry.entry_id, "domain": "marketplace", "issue_id": "restart_required_cudy"}
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.translation_key == "remote_fixable_issue"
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


async def test_a_copy_is_not_copied_again(hass, remote, config_entry):
    """Linked both ways, each instance would copy the other's copies, one level deeper each time."""
    copy = {**RESTART, "domain": DOMAIN, "issue_id": "entry_marketplace_restart", "translation_key": "remote_fixable_issue"}
    remote.issues = [copy, RESTART]
    await setup_entry(hass, config_entry)
    await wait_for(lambda: _shown(hass))
    assert list(_shown(hass)) == [f"{config_entry.entry_id}_marketplace_restart_required_cudy"]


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


CONFIRM = {"type": "form", "step_id": "confirm_restart", "data_schema": []}
ASKS = {"type": "form", "step_id": "options", "data_schema": [{"name": "mode", "required": True, "type": "string"}]}


async def _fix_here(hass, hass_client, remote, config_entry):
    """Open the repair from Settings → Repairs of this instance and submit its confirmation: the last answer."""
    remote.issues = [RESTART]
    remote.issue_texts = TEXTS
    assert await async_setup_component(hass, "repairs", {})
    await setup_entry(hass, config_entry)
    await wait_for(lambda: _shown(hass))
    client = await hass_client()
    issue_id = f"{config_entry.entry_id}_marketplace_restart_required_cudy"
    response = await client.post("/api/repairs/issues/fix", json={"handler": DOMAIN, "issue_id": issue_id})
    step = await response.json()
    assert step["step_id"] == "confirm"
    assert step["description_placeholders"]["remote"] == "Garage"
    assert remote.fix_requests == []  # nothing runs on the remote before the confirmation
    response = await client.post(f"/api/repairs/issues/fix/{step['flow_id']}", json={})
    return await response.json()


async def test_a_restart_is_fixed_on_the_remote(hass, hass_client, remote, config_entry):
    """The restart after an update on the remote: confirmed here, run there."""
    remote.fix_steps = [CONFIRM, {"type": "create_entry"}]
    result = await _fix_here(hass, hass_client, remote, config_entry)

    assert result["type"] == "create_entry"
    assert remote.fix_requests == [
        ("POST", "/api/repairs/issues/fix", {"handler": "marketplace", "issue_id": "restart_required_cudy"}),
        ("POST", "/api/repairs/issues/fix/f1", {}),
    ]


@pytest.mark.parametrize("case", ["asks", "not_admin"])
async def test_left_to_the_remote(hass, hass_client, remote, config_entry, case):
    """A repair that asks for answers, or a token that may not fix: the link to the remote, no flow left open there."""
    remote.fix_steps = [ASKS]
    if case == "not_admin":
        remote.fix_status = 401
    result = await _fix_here(hass, hass_client, remote, config_entry)

    assert result["type"] == "abort"
    assert result["reason"] == "fix_on_remote"
    assert result["description_placeholders"]["url"] == f"http://127.0.0.1:{remote.server.port}/config/repairs"
    if case == "asks":
        assert remote.fix_requests[-1] == ("DELETE", "/api/repairs/issues/fix/f1", None)
    else:
        assert [method for method, _path, _body in remote.fix_requests] == ["POST"]


async def test_turned_off_in_the_options(hass, remote, config_entry):
    """On unless turned off (#478): the ones shown go away, and the remote is no longer asked for them."""
    remote.issues = [RESTART]
    await setup_entry(hass, config_entry)
    await wait_for(lambda: _shown(hass))
    await wait_for(lambda: connection_state(hass) == "connected")
    reads = remote.received["repairs/list_issues"]

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    field = next(key for key in result["data_schema"].schema if key.schema == "relay_repairs")
    assert field.default() is True
    for answer in ({"service_prefix": "garage_", "relay_repairs": False}, {"include": {}, "exclude": {}}, {}, {}):
        result = await hass.config_entries.options.async_configure(result["flow_id"], answer)
    assert config_entry.options["relay_repairs"] is False

    await wait_for(lambda: remote.connection_count == 2)  # saving reloads the entry
    await wait_for(lambda: connection_state(hass) == "connected")
    await remote.push_event({"action": "create"}, "repairs_issue_registry_updated")
    await hass.async_block_till_done()
    assert _shown(hass) == {}
    assert remote.received["repairs/list_issues"] == reads

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    field = next(key for key in result["data_schema"].schema if key.schema == "relay_repairs")
    assert field.default() is False
    hass.config_entries.options.async_abort(result["flow_id"])
