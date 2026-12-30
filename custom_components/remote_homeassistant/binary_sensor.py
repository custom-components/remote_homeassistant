"""Binary sensor platform: whether the link to a remote is up, simpler to automate than its seven states (#221)."""
from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from . import STATE_CONNECTED
from .const import DOMAIN

PARALLEL_UPDATES = 0  # pushed by the link


async def async_setup_entry(hass, config_entry, async_add_entities):
    async_add_entities([ConnectivitySensor(config_entry)])


class ConnectivitySensor(BinarySensorEntity):
    """On while the link is up and the states of the remote come in."""

    _attr_has_entity_name = True
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY  # its name too, translated by Home Assistant
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_should_poll = False

    def __init__(self, config_entry):
        self._remote = config_entry.runtime_data
        self._signal = f"remote_homeassistant_{config_entry.unique_id}"
        self._attr_unique_id = f"{config_entry.unique_id}_connectivity"
        self._attr_device_info = DeviceInfo(  # named here too: its entity ID has the name, whichever platform comes first
            identifiers={(DOMAIN, f"remote_{config_entry.unique_id}")}, name=config_entry.title)

    @property
    def is_on(self):
        return self._remote.state == STATE_CONNECTED

    async def async_added_to_hass(self):
        @callback
        def changed(_state):
            self.async_write_ha_state()

        self.async_on_remove(async_dispatcher_connect(self.hass, self._signal, changed))
