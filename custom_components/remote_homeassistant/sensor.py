"""Sensor platform for connection status.."""
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_VERIFY_SSL
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import DeviceInfo

from . import (STATE_AUTH_INVALID, STATE_AUTH_REQUIRED, STATE_CONNECTED,
               STATE_CONNECTING, STATE_DISCONNECTED, STATE_INIT,
               STATE_RECONNECTING)
from .const import (DOMAIN, CONF_ENTITY_PREFIX,
                    CONF_ENTITY_FRIENDLY_NAME_PREFIX,
                    CONF_SECURE, CONF_MAX_MSG_SIZE,
                    DEFAULT_MAX_MSG_SIZE)

PARALLEL_UPDATES = 0  # pushed by the link, never polled


async def async_setup_entry(hass, config_entry, async_add_entities):
    """Set up sensor based ok config entry."""
    async_add_entities([ConnectionStatusSensor(config_entry)])


class ConnectionStatusSensor(SensorEntity):
    """Representation of a remote_homeassistant sensor."""

    _attr_has_entity_name = True
    _attr_translation_key = "connection"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = [
        STATE_INIT,
        STATE_CONNECTING,
        STATE_CONNECTED,
        STATE_RECONNECTING,
        STATE_DISCONNECTED,
        STATE_AUTH_INVALID,
        STATE_AUTH_REQUIRED,
    ]
    _attr_should_poll = False

    def __init__(self, config_entry):
        """Initialize the remote_homeassistant sensor."""
        self._entry = config_entry
        self._attr_native_value = config_entry.runtime_data.state

        proto = 'https' if config_entry.data.get(CONF_SECURE) else 'http'
        host = config_entry.data[CONF_HOST]
        port = config_entry.data[CONF_PORT]
        self._attr_unique_id = config_entry.unique_id
        self._attr_device_info = DeviceInfo(
            # The remote's name, not its address: the name ends up in the entity ID.
            name=config_entry.title,
            configuration_url=f"{proto}://{host}:{port}",
            identifiers={(DOMAIN, f"remote_{self._attr_unique_id}")},
        )

    @property
    def extra_state_attributes(self):
        """Return device state attributes."""
        return {
            "host": self._entry.data[CONF_HOST],
            "port": self._entry.data[CONF_PORT],
            "secure": self._entry.data.get(CONF_SECURE, False),
            "verify_ssl": self._entry.data.get(CONF_VERIFY_SSL, False),
            "max_msg_size": self._entry.data.get(CONF_MAX_MSG_SIZE, DEFAULT_MAX_MSG_SIZE),
            "entity_prefix": self._entry.options.get(CONF_ENTITY_PREFIX, ""),
            "entity_friendly_name_prefix": self._entry.options.get(CONF_ENTITY_FRIENDLY_NAME_PREFIX, ""),
            "uuid": self.unique_id,
        }

    async def async_added_to_hass(self):
        """Subscribe to events."""
        await super().async_added_to_hass()

        def _update_handler(state):
            """Update entity state when status was updated."""
            self._attr_native_value = state
            self.schedule_update_ha_state()

        signal = f"remote_homeassistant_{self._entry.unique_id}"
        self.async_on_remove(
            async_dispatcher_connect(self.hass, signal, _update_handler)
        )
