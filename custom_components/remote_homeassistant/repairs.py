"""Fix a repair of the remote from here, when it only asks for confirmations."""
from __future__ import annotations

from homeassistant.components.repairs import RepairsFlow
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN


async def async_create_fix_flow(hass, issue_id, data):
    """Fix flow of a repair shown from a remote."""
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    return RemoteRepairFlow(data, dict(issue.translation_placeholders or {}) if issue else {})


class RemoteRepairFlow(RepairsFlow):
    """Confirm here, naming the remote, then run the repair there."""

    def __init__(self, data, placeholders):
        self._data = data or {}
        self._placeholders = placeholders

    async def async_step_init(self, user_input=None):
        return await self.async_step_confirm()

    async def async_step_confirm(self, user_input=None):
        if user_input is None:
            return self.async_show_form(step_id="confirm", description_placeholders=self._placeholders)
        entry = self.hass.config_entries.async_get_entry(self._data.get("entry_id", ""))
        remote = getattr(entry, "runtime_data", None)
        if remote is not None and await remote.async_fix_repair(self._data["domain"], self._data["issue_id"]):
            return self.async_create_entry(data={})
        return self.async_abort(reason="fix_on_remote", description_placeholders=self._placeholders)
