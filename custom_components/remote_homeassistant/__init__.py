"""
Connect two Home Assistant instances via the Websocket API.

For more details about this component, please refer to the documentation at
https://home-assistant.io/components/remote_homeassistant/
"""
from __future__ import annotations
import asyncio
import logging

import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntry
from homeassistant.const import (CONF_ABOVE, CONF_ACCESS_TOKEN, CONF_BELOW,
                                 CONF_DOMAINS, CONF_ENTITIES, CONF_ENTITY_ID,
                                 CONF_EXCLUDE, CONF_HOST, CONF_INCLUDE,
                                 CONF_PORT, CONF_UNIT_OF_MEASUREMENT,
                                 CONF_VERIFY_SSL, SERVICE_RELOAD)
from homeassistant.core import HomeAssistant, callback, valid_domain
from homeassistant.helpers.instance_id import async_get as async_get_instance_id
from homeassistant.helpers.reload import async_integration_yaml_config
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.helpers.typing import ConfigType
from homeassistant.setup import async_setup_component

from custom_components.remote_homeassistant.views import DiscoveryInfoView

from .const import (CONF_CAMERA_INTERVAL, CONF_LOAD_COMPONENTS, CONF_OPTIONS,
                    CONF_SERVICE_PREFIX, CONF_SERVICES,
                    DOMAIN, REMOTE_ID, DEFAULT_MAX_MSG_SIZE)
from .entity_filter import is_pattern
from .connection import (  # noqa: F401  re-exported: sensor, diagnostics, config flow, tests
    DATA_CUSTOMIZE, STATE_AUTH_INVALID, STATE_AUTH_REQUIRED, STATE_CONNECTED, STATE_CONNECTING,
    STATE_DISCONNECTED, STATE_INIT, STATE_RECONNECTING, RemoteConnection, describe_error)
from .registry_ids import NOTED_PREFIX, delete_issues, forget, ids_in_use, note_sources
from .rest_api import async_get_discovery_info

_LOGGER = logging.getLogger(__name__)

PLATFORMS = ["sensor", "binary_sensor", "camera"]

CONF_INSTANCES = "instances"
CONF_SECURE = "secure"
CONF_SUBSCRIBE_EVENTS = "subscribe_events"
CONF_ENTITY_PREFIX = "entity_prefix"
CONF_ENTITY_FRIENDLY_NAME_PREFIX = "entity_friendly_name_prefix"
CONF_FILTER = "filter"
CONF_MAX_MSG_SIZE = "max_message_size"
CONF_LABELS = "labels"
CONF_AREAS = "areas"
CONF_INTEGRATIONS = "integrations"
CONF_HIDDEN = "hidden"


DEFAULT_ENTITY_PREFIX = ""
DEFAULT_ENTITY_FRIENDLY_NAME_PREFIX = ""

def entity_ids_or_patterns(value):
    """Entity IDs as Home Assistant validates them, or shell patterns such as sensor.*_battery."""
    if value is None:
        raise vol.Invalid("Entity IDs can not be None")
    if isinstance(value, str):
        value = [item.strip() for item in value.split(",")]
    return [
        item.lower() if isinstance(item, str) and is_pattern(item) else cv.entity_id(item)
        for item in cv.ensure_list(value)
    ]


FILTER_SCHEMA = vol.Schema(
    {
        vol.Optional(CONF_ENTITIES, default=[]): entity_ids_or_patterns,
        vol.Optional(CONF_DOMAINS, default=[]): vol.All(cv.ensure_list, [cv.string]),
        vol.Optional(CONF_LABELS, default=[]): vol.All(cv.ensure_list, [cv.string]),  # label IDs of the remote
        vol.Optional(CONF_AREAS, default=[]): vol.All(cv.ensure_list, [cv.string]),  # area IDs of the remote
        vol.Optional(CONF_INTEGRATIONS, default=[]): vol.All(cv.ensure_list, [cv.string]),  # such as mqtt
    }
)
EXCLUDE_SCHEMA = FILTER_SCHEMA.extend({vol.Optional(CONF_HIDDEN, default=False): cv.boolean})

INSTANCES_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST): cv.string,
        vol.Optional(CONF_PORT, default=8123): cv.port,
        vol.Optional(CONF_SECURE, default=False): cv.boolean,
        vol.Optional(CONF_VERIFY_SSL, default=True): cv.boolean,
        vol.Required(CONF_ACCESS_TOKEN): cv.string,
        vol.Optional(CONF_MAX_MSG_SIZE, default=DEFAULT_MAX_MSG_SIZE): vol.Coerce(int),
        vol.Optional(CONF_EXCLUDE, default={}): EXCLUDE_SCHEMA,
        vol.Optional(CONF_INCLUDE, default={}): FILTER_SCHEMA,
        vol.Optional(CONF_FILTER, default=[]): vol.All(
            cv.ensure_list,
            [
                vol.Schema(
                    {
                        vol.Optional(CONF_ENTITY_ID): cv.string,
                        vol.Optional(CONF_UNIT_OF_MEASUREMENT): cv.string,
                        vol.Optional(CONF_ABOVE): vol.Coerce(float),
                        vol.Optional(CONF_BELOW): vol.Coerce(float),
                    }
                )
            ],
        ),
        vol.Optional(CONF_SUBSCRIBE_EVENTS): cv.ensure_list,
        vol.Optional(CONF_ENTITY_PREFIX,
            default=DEFAULT_ENTITY_PREFIX): cv.string,
        vol.Optional(CONF_ENTITY_FRIENDLY_NAME_PREFIX,
            default=DEFAULT_ENTITY_FRIENDLY_NAME_PREFIX): cv.string,
        vol.Optional(CONF_LOAD_COMPONENTS): cv.ensure_list,
        vol.Required(CONF_SERVICE_PREFIX, default="remote_"): cv.string,
        vol.Optional(CONF_SERVICES): cv.ensure_list,
        vol.Optional("registry_metadata_entities"): cv.entity_ids,
        vol.Optional(CONF_CAMERA_INTERVAL): vol.All(vol.Coerce(float), vol.Range(min=0, max=3600)),  # as in the options form
    }
)

CONFIG_SCHEMA = vol.Schema(
    {
        DOMAIN: vol.Schema(
            {
                vol.Required(CONF_INSTANCES): vol.All(
                    cv.ensure_list, [INSTANCES_SCHEMA]
                ),
            }
        ),
    },
    extra=vol.ALLOW_EXTRA,
)


def async_yaml_to_config_entry(instance_conf):
    """Convert YAML config into data and options used by a config entry."""
    conf = instance_conf.copy()
    options = {}

    for side in (CONF_INCLUDE, CONF_EXCLUDE):
        for key, value in conf.pop(side, {}).items():  # include: {entities: ...} -> include_entities
            options[f"{side}_{key}"] = value

    for option in [
        CONF_FILTER,
        CONF_SUBSCRIBE_EVENTS,
        CONF_ENTITY_PREFIX,
        CONF_ENTITY_FRIENDLY_NAME_PREFIX,
        CONF_LOAD_COMPONENTS,
        CONF_SERVICE_PREFIX,
        CONF_SERVICES,
        CONF_CAMERA_INTERVAL,
        "registry_metadata_entities",
    ]:
        if option in conf:
            options[option] = conf.pop(option)

    return conf, options


def yaml_applies(entry, position):
    """Whether the YAML sets this entry up. Else it would replace what the user chose in the UI, the entity IDs included."""
    if entry.source == SOURCE_IMPORT:
        return True
    _LOGGER.warning("YAML remote instance #%s is ignored: this remote was not set up from YAML, its options are in the UI. "
                    "Remove it from configuration.yaml", position)
    return False


async def _async_update_config_entry_if_from_yaml(hass, entries_by_id, conf, position):
    """Update a config entry with the latest yaml."""
    try:
        info = await async_get_discovery_info(
            hass,
            conf[CONF_HOST],
            conf[CONF_PORT],
            conf[CONF_SECURE],
            conf[CONF_ACCESS_TOKEN],
            conf[CONF_VERIFY_SSL],
        )
    except Exception as err:  # pylint: disable=broad-except
        _LOGGER.error("YAML reload of remote instance #%s failed: %s", position, describe_error(err, conf[CONF_HOST]))
    else:
        entry = entries_by_id.get(info["uuid"])
        if entry and yaml_applies(entry, position):
            data, options = async_yaml_to_config_entry(conf)
            if NOTED_PREFIX in entry.data:
                data[NOTED_PREFIX] = entry.data[NOTED_PREFIX]
            hass.config_entries.async_update_entry(entry, data=data, options=options)


async def setup_remote_instance(hass: HomeAssistant.core.HomeAssistant):
    hass.http.register_view(DiscoveryInfoView())


async def async_setup(hass: HomeAssistant.core.HomeAssistant, config: ConfigType):
    """Set up the remote_homeassistant component."""

    async def _handle_reload(service):
        """Handle reload service call."""
        config = await async_integration_yaml_config(hass, DOMAIN)

        if not config or DOMAIN not in config:
            return

        current_entries = hass.config_entries.async_entries(DOMAIN)
        entries_by_id = {entry.unique_id: entry for entry in current_entries}

        instances = config[DOMAIN][CONF_INSTANCES]
        update_tasks = [
            _async_update_config_entry_if_from_yaml(hass, entries_by_id, instance, position)
            for position, instance in enumerate(instances, 1)
        ]

        await asyncio.gather(*update_tasks)

    hass.async_create_task(setup_remote_instance(hass))

    async_register_admin_service(hass,
        DOMAIN,
        SERVICE_RELOAD,
        _handle_reload,
    )

    instances = config.get(DOMAIN, {}).get(CONF_INSTANCES, [])
    for position, instance in enumerate(instances, 1):  # logs name an instance by its position, not its address
        hass.async_create_task(
            hass.config_entries.flow.async_init(
                DOMAIN, context={"source": SOURCE_IMPORT, "yaml_position": position}, data=instance
            )
        )

    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry):
    """Set up Remote Home-Assistant from a config entry."""
    if entry.unique_id != REMOTE_ID:
        note_sources(hass, entry)
    _async_import_options_from_yaml(hass, entry)
    if entry.unique_id == REMOTE_ID:
        hass.async_create_task(setup_remote_instance(hass))
        return True
    else:
        await async_get_instance_id(hass)  # here: a link cut during its first read would block 2024.12 for good
        remote = RemoteConnection(hass, entry)
        entry.runtime_data = remote
        entry.async_on_unload(entry.add_update_listener(_update_listener))

        for domain in entry.options.get(CONF_LOAD_COMPONENTS, []):
            if not valid_domain(domain):  # free text in the options form
                _LOGGER.warning("%s: ignoring the component %r, expected a domain", remote.log_name, domain)
                continue
            hass.async_create_task(async_setup_component(hass, domain, {}))

        # Awaited here: since 2026.12, Home Assistant raises when a forward started
        # during setup ends after it, and the link would then never connect.
        with ids_in_use(hass, entry):
            await hass.config_entries.async_forward_entry_setups(entry, ["sensor", "binary_sensor"])
        reason = ""
        try:
            await hass.config_entries.async_forward_entry_setups(entry, ["camera"])
        except ImportError as err:
            reason = f": {err}"  # Home Assistant's camera needs numpy and turbojpeg, which a core-only install can lack
        if remote.add_cameras is None:  # also when the component set-up fails: Home Assistant only logs it
            _LOGGER.warning("%s: remote cameras stay plain states, the camera component cannot load%s",
                            remote.log_name, reason)
        remote.async_start()

        return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry):
    """Unload a config entry."""
    if entry.unique_id == REMOTE_ID:
        return True  # a remote node only serves the discovery view: nothing to stop
    remote = entry.runtime_data
    remote._is_stopping = True  # no state reaches platforms being unloaded
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        remote._is_stopping = False  # still loaded: its link keeps working
        return False
    await remote.async_stop()
    return True


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry):
    """Forget its entities, and what was said about them."""
    delete_issues(hass, entry)
    forget(hass, entry)


async def async_remove_config_entry_device(hass: HomeAssistant, entry: ConfigEntry, device_entry):
    """Delete on the page of a device: by hand, as Home Assistant removes its entities and their settings with it."""
    remote = getattr(entry, "runtime_data", None)
    return remote is not None and remote.registry_metadata.removable(device_entry)


@callback
def _async_import_options_from_yaml(hass: HomeAssistant, entry: ConfigEntry):
    """Import options from YAML into options section of config entry."""
    if CONF_OPTIONS in entry.data:
        data = entry.data.copy()
        options = data.pop(CONF_OPTIONS)
        hass.config_entries.async_update_entry(entry, data=data, options=options)


async def _update_listener(hass, config_entry):
    """Update listener."""
    await hass.config_entries.async_reload(config_entry.entry_id)

