"""Cameras of the remote instance, served by the local one."""
import time

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import callback

PARALLEL_UPDATES = 0  # states are pushed by the link; images are fetched on demand
# Set by the local camera itself: the remote's token and picture URL must never replace them.
OWN_ATTRIBUTES = {
    "access_token", "entity_picture", "friendly_name", "supported_features", "brand", "model_name",
    "motion_detection", "frontend_stream_type", "unique_id",
}


async def async_setup_entry(hass, config_entry, async_add_entities):
    """Let the connection add a camera when the remote instance relays one."""
    remote = config_entry.runtime_data
    remote.add_cameras = async_add_entities


class RemoteCamera(Camera):
    """State relayed from a remote camera, images fetched from it only when someone looks."""

    # Live view: 1 image/s instead of 2, the link is often metered (4G).
    _attr_frame_interval = 1.0
    # No device behind it: the name stays the remote camera's friendly name.
    _attr_has_entity_name = True

    def __init__(self, remote, remote_entity_id, unique_id):
        super().__init__()
        self._remote = remote
        self._remote_entity_id = remote_entity_id
        self._attr_unique_id = unique_id
        self._added = False
        self._last_image = (None, 0.0, None)  # (size asked, when, image)

    @callback
    def async_update_from_remote(self, state, attributes):
        self._attr_name = attributes.get("friendly_name")
        self._attr_available = state != STATE_UNAVAILABLE
        self._attr_is_recording = state == "recording"
        self._attr_is_streaming = state == "streaming"
        self._attr_brand = attributes.get("brand")
        self._attr_model = attributes.get("model_name")
        self._attr_motion_detection_enabled = bool(attributes.get("motion_detection"))
        # No stream: the remote does not expose its source. The live view is MJPEG built from images.
        self._attr_supported_features = CameraEntityFeature(
            int(attributes.get("supported_features") or 0) & CameraEntityFeature.ON_OFF
        )
        # What the remote camera adds of its own (battery, last motion...): templates read it, as on 4.6.
        self._attr_extra_state_attributes = {
            key: value for key, value in attributes.items() if key not in OWN_ATTRIBUTES
        }
        self._write()

    @callback
    def async_set_unavailable(self):
        """The link dropped: keep the entity, show it unavailable."""
        self._attr_available = False
        self._write()

    @callback
    def _write(self):
        # Updates can arrive before the entity is added, or after it is removed.
        if self._added:
            self.async_write_ha_state()

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self._added = True
        self._remote.cameras[self._remote_entity_id] = self  # again after a rename, which re-adds it

    async def async_will_remove_from_hass(self):
        self._added = False
        if self._remote.cameras.get(self._remote_entity_id) is self:
            del self._remote.cameras[self._remote_entity_id]
        await super().async_will_remove_from_hass()

    async def async_camera_image(self, width=None, height=None):
        params = {key: value for key, value in (("width", width), ("height", height)) if value}
        size, when, image = self._last_image
        if image is not None and size == params and time.monotonic() - when < self.frame_interval:
            return image  # viewers of the same camera share one image per interval
        image = await self._remote.async_fetch(f"/api/camera_proxy/{self._remote_entity_id}", params)
        self._last_image = (params, time.monotonic(), image)
        return image

    # Controls go to the remote camera; snapshot, record and play_stream stay local.
    async def async_turn_on(self):
        await self._remote.async_call_service("camera", "turn_on", self._remote_entity_id)

    async def async_turn_off(self):
        await self._remote.async_call_service("camera", "turn_off", self._remote_entity_id)

    async def async_enable_motion_detection(self):
        await self._remote.async_call_service("camera", "enable_motion_detection", self._remote_entity_id)

    async def async_disable_motion_detection(self):
        await self._remote.async_call_service("camera", "disable_motion_detection", self._remote_entity_id)
