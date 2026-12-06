"""Fix a remote repair from here, when it only asks for a confirmation."""
from homeassistant.components.repairs import RepairsFlow
from homeassistant.helpers import issue_registry as ir

from .const import CONF_REMOTE_CONNECTION, DOMAIN


async def async_create_fix_flow(hass, issue_id, data):
    """Fix flow of a repair mirrored from the remote instance."""
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    return RemoteIssueFixFlow(data, issue.translation_placeholders)


class RemoteIssueFixFlow(RepairsFlow):
    """Confirm here, then run the repair on the remote instance."""

    def __init__(self, data, placeholders):
        self._data = data
        self._placeholders = placeholders

    async def async_step_init(self, user_input=None):
        return await self.async_step_confirm()

    async def async_step_confirm(self, user_input=None):
        if user_input is None:
            return self.async_show_form(
                step_id="confirm", description_placeholders=self._placeholders
            )
        entry_data = self.hass.data.get(DOMAIN, {}).get(self._data["entry_id"])
        if entry_data and await entry_data[CONF_REMOTE_CONNECTION].async_fix_issue(
            self._data["domain"], self._data["issue_id"]
        ):
            return self.async_create_entry(data={})
        return self.async_abort(reason="fix_on_remote")
