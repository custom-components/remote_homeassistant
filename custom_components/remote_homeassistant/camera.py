"""Cameras of the remote instance, served by the local one."""
from homeassistant.components.camera import Camera
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import callback

from .const import CONF_REMOTE_CONNECTION, DOMAIN


async def async_setup_entry(hass, config_entry, async_add_entities):
    """Let the connection add a camera when the remote instance relays one."""
    remote = hass.data[DOMAIN][config_entry.entry_id][CONF_REMOTE_CONNECTION]
    remote.add_cameras = async_add_entities


class RemoteCamera(Camera):
    """State relayed from the remote camera, images fetched from it on demand."""

    def __init__(self, remote, remote_entity_id, unique_id):
        super().__init__()
        self._remote = remote
        self._remote_entity_id = remote_entity_id
        self._attr_unique_id = unique_id

    @callback
    def async_update_from_remote(self, state, attributes):
        self._attr_name = attributes.get("friendly_name")
        self._attr_available = state != STATE_UNAVAILABLE
        self._attr_is_recording = state == "recording"
        self._attr_is_streaming = state == "streaming"
        if self.hass is not None:
            self.async_write_ha_state()

    async def async_camera_image(self, width=None, height=None):
        params = {k: v for k, v in (("width", width), ("height", height)) if v}
        return await self._remote.async_api(
            "get", f"/api/camera_proxy/{self._remote_entity_id}", params=params
        )
