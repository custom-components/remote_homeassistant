"""
Connect two Home Assistant instances via the Websocket API.

For more details about this component, please refer to the documentation at
https://home-assistant.io/components/remote_homeassistant/
"""
from __future__ import annotations
import asyncio
from typing import Optional
import copy
import fnmatch
import inspect
import logging
import re

import aiohttp
from aiohttp import ClientWebSocketResponse
import homeassistant.components.websocket_api.auth as api
import homeassistant.helpers.config_validation as cv
import voluptuous as vol
try:
    from homeassistant.core_config import DATA_CUSTOMIZE
except (ModuleNotFoundError, ImportError):
    # hass 2024.10 or older
    from homeassistant.config import DATA_CUSTOMIZE
from homeassistant.components import persistent_notification
from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntry
from homeassistant.const import (CONF_ABOVE, CONF_ACCESS_TOKEN, CONF_BELOW,
                                 CONF_DOMAINS, CONF_ENTITIES, CONF_ENTITY_ID,
                                 CONF_EXCLUDE, CONF_HOST, CONF_INCLUDE,
                                 CONF_PORT, CONF_UNIT_OF_MEASUREMENT,
                                 CONF_VERIFY_SSL, EVENT_CALL_SERVICE,
                                 EVENT_HOMEASSISTANT_STOP, EVENT_STATE_CHANGED,
                                 SERVICE_RELOAD, STATE_UNAVAILABLE)
from homeassistant.core import (Context, EventOrigin, HomeAssistant, callback,
                                split_entity_id)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.reload import async_integration_yaml_config
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.helpers.typing import ConfigType
from homeassistant.setup import async_setup_component

from custom_components.remote_homeassistant.views import DiscoveryInfoView

from .const import (CONF_EXCLUDE_DOMAINS, CONF_EXCLUDE_ENTITIES,
                    CONF_INCLUDE_DOMAINS, CONF_INCLUDE_ENTITIES,
                    CONF_LOAD_COMPONENTS, CONF_OPTIONS, CONF_REMOTE_CONNECTION,
                    CONF_SERVICE_PREFIX, CONF_SERVICES, CONF_UNSUB_LISTENER,
                    DOMAIN, REMOTE_ID, DEFAULT_MAX_MSG_SIZE)
from .proxy_services import ProxyServices
from .rest_api import UnsupportedVersion, async_get_discovery_info

_LOGGER = logging.getLogger(__name__)

PLATFORMS = ["sensor", "camera"]

CONF_INSTANCES = "instances"
CONF_SECURE = "secure"
CONF_SUBSCRIBE_EVENTS = "subscribe_events"
CONF_ENTITY_PREFIX = "entity_prefix"
CONF_ENTITY_FRIENDLY_NAME_PREFIX = "entity_friendly_name_prefix"
CONF_FILTER = "filter"
CONF_MAX_MSG_SIZE = "max_message_size"

STATE_INIT = "initializing"
STATE_CONNECTING = "connecting"
STATE_CONNECTED = "connected"
STATE_AUTH_INVALID = "auth_invalid"
STATE_AUTH_REQUIRED = "auth_required"
STATE_RECONNECTING = "reconnecting"
STATE_DISCONNECTED = "disconnected"

DEFAULT_ENTITY_PREFIX = ""
DEFAULT_ENTITY_FRIENDLY_NAME_PREFIX = ""

INSTANCES_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST): cv.string,
        vol.Optional(CONF_PORT, default=8123): cv.port,
        vol.Optional(CONF_SECURE, default=False): cv.boolean,
        vol.Optional(CONF_VERIFY_SSL, default=True): cv.boolean,
        vol.Required(CONF_ACCESS_TOKEN): cv.string,
        vol.Optional(CONF_MAX_MSG_SIZE, default=DEFAULT_MAX_MSG_SIZE): vol.Coerce(int),
        vol.Optional(CONF_EXCLUDE, default={}): vol.Schema(
            {
                vol.Optional(CONF_ENTITIES, default=[]): cv.entity_ids,
                vol.Optional(CONF_DOMAINS, default=[]): vol.All(
                    cv.ensure_list, [cv.string]
                ),
            }
        ),
        vol.Optional(CONF_INCLUDE, default={}): vol.Schema(
            {
                vol.Optional(CONF_ENTITIES, default=[]): cv.entity_ids,
                vol.Optional(CONF_DOMAINS, default=[]): vol.All(
                    cv.ensure_list, [cv.string]
                ),
            }
        ),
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

# aiohttp pings an idle link and closes it when no pong comes within half this time
HEARTBEAT_INTERVAL = 60
RECONNECT_INTERVAL = 10

INTERNALLY_USED_EVENTS = [EVENT_STATE_CHANGED]


def async_yaml_to_config_entry(instance_conf):
    """Convert YAML config into data and options used by a config entry."""
    conf = instance_conf.copy()
    options = {}

    if CONF_INCLUDE in conf:
        include = conf.pop(CONF_INCLUDE)
        if CONF_ENTITIES in include:
            options[CONF_INCLUDE_ENTITIES] = include[CONF_ENTITIES]
        if CONF_DOMAINS in include:
            options[CONF_INCLUDE_DOMAINS] = include[CONF_DOMAINS]

    if CONF_EXCLUDE in conf:
        exclude = conf.pop(CONF_EXCLUDE)
        if CONF_ENTITIES in exclude:
            options[CONF_EXCLUDE_ENTITIES] = exclude[CONF_ENTITIES]
        if CONF_DOMAINS in exclude:
            options[CONF_EXCLUDE_DOMAINS] = exclude[CONF_DOMAINS]

    for option in [
        CONF_FILTER,
        CONF_SUBSCRIBE_EVENTS,
        CONF_ENTITY_PREFIX,
        CONF_ENTITY_FRIENDLY_NAME_PREFIX,
        CONF_LOAD_COMPONENTS,
        CONF_SERVICE_PREFIX,
        CONF_SERVICES,
    ]:
        if option in conf:
            options[option] = conf.pop(option)

    return conf, options


async def _async_update_config_entry_if_from_yaml(hass, entries_by_id, conf):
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
    except Exception:
        _LOGGER.exception(f"reload of {conf[CONF_HOST]} failed")
    else:
        entry = entries_by_id.get(info["uuid"])
        if entry:
            data, options = async_yaml_to_config_entry(conf)
            hass.config_entries.async_update_entry(entry, data=data, options=options)


async def setup_remote_instance(hass: HomeAssistant.core.HomeAssistant):
    hass.http.register_view(DiscoveryInfoView())


async def async_setup(hass: HomeAssistant.core.HomeAssistant, config: ConfigType):
    """Set up the remote_homeassistant component."""
    hass.data.setdefault(DOMAIN, {})

    async def _handle_reload(service):
        """Handle reload service call."""
        config = await async_integration_yaml_config(hass, DOMAIN)

        if not config or DOMAIN not in config:
            return

        current_entries = hass.config_entries.async_entries(DOMAIN)
        entries_by_id = {entry.unique_id: entry for entry in current_entries}

        instances = config[DOMAIN][CONF_INSTANCES]
        update_tasks = [
            _async_update_config_entry_if_from_yaml(hass, entries_by_id, instance)
            for instance in instances
        ]

        await asyncio.gather(*update_tasks)

    hass.async_create_task(setup_remote_instance(hass))

    async_register_admin_service(hass,
        DOMAIN,
        SERVICE_RELOAD,
        _handle_reload,
    )

    instances = config.get(DOMAIN, {}).get(CONF_INSTANCES, [])
    for instance in instances:
        hass.async_create_task(
            hass.config_entries.flow.async_init(
                DOMAIN, context={"source": SOURCE_IMPORT}, data=instance
            )
        )

    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry):
    """Set up Remote Home-Assistant from a config entry."""
    _async_import_options_from_yaml(hass, entry)
    if entry.unique_id == REMOTE_ID:
        hass.async_create_task(setup_remote_instance(hass))
        return True
    else:
        remote = RemoteConnection(hass, entry)

        hass.data[DOMAIN][entry.entry_id] = {
            CONF_REMOTE_CONNECTION: remote,
            CONF_UNSUB_LISTENER: entry.add_update_listener(_update_listener),
        }

        for domain in entry.options.get(CONF_LOAD_COMPONENTS, []):
            hass.async_create_task(async_setup_component(hass, domain, {}))

        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

        async def _async_stop_handler(event):
            """Stop when Home Assistant is shutting down."""
            await remote.async_stop()

        entry.async_on_unload(
            hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop_handler)
        )
        entry.async_on_unload(
            hass.bus.async_listen(
                er.EVENT_ENTITY_REGISTRY_UPDATED, remote.async_entity_renamed
            )
        )
        # In the background: an unreachable remote must not hold up startup
        remote.async_start_task(remote.async_connect())

        return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry):
    """Unload a config entry."""
    unload_ok = all(
        await asyncio.gather(
            *[
                hass.config_entries.async_forward_entry_unload(entry, platform)
                for platform in PLATFORMS
            ]
        )
    )

    if unload_ok:
        data = hass.data[DOMAIN].pop(entry.entry_id)
        await data[CONF_REMOTE_CONNECTION].async_stop()
        data[CONF_UNSUB_LISTENER]()

    return unload_ok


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


class RemoteConnection:
    """A Websocket connection to a remote home-assistant instance."""

    def __init__(self, hass, config_entry):
        """Initialize the connection."""
        self._hass = hass
        self._entry = config_entry
        self._secure = config_entry.data.get(CONF_SECURE, False)
        self._verify_ssl = config_entry.data.get(CONF_VERIFY_SSL, False)
        self._access_token = config_entry.data.get(CONF_ACCESS_TOKEN)
        self._max_msg_size = config_entry.data.get(CONF_MAX_MSG_SIZE, DEFAULT_MAX_MSG_SIZE)

        # see homeassistant/components/influxdb/__init__.py
        # for include/exclude logic
        self._whitelist_e = set(config_entry.options.get(CONF_INCLUDE_ENTITIES, []))
        self._whitelist_d = set(config_entry.options.get(CONF_INCLUDE_DOMAINS, []))
        self._blacklist_e = set(config_entry.options.get(CONF_EXCLUDE_ENTITIES, []))
        self._blacklist_d = set(config_entry.options.get(CONF_EXCLUDE_DOMAINS, []))

        self._filter = [
            {
                CONF_ENTITY_ID: re.compile(fnmatch.translate(f.get(CONF_ENTITY_ID)))
                if f.get(CONF_ENTITY_ID)
                else None,
                CONF_UNIT_OF_MEASUREMENT: f.get(CONF_UNIT_OF_MEASUREMENT),
                CONF_ABOVE: f.get(CONF_ABOVE),
                CONF_BELOW: f.get(CONF_BELOW),
            }
            for f in config_entry.options.get(CONF_FILTER, [])
        ]

        self._subscribe_events = set(
            config_entry.options.get(CONF_SUBSCRIBE_EVENTS, []) + INTERNALLY_USED_EVENTS
        )
        self._entity_prefix = config_entry.options.get(
            CONF_ENTITY_PREFIX, "")
        self._entity_friendly_name_prefix = config_entry.options.get(
            CONF_ENTITY_FRIENDLY_NAME_PREFIX, "")

        self._connection : Optional[ClientWebSocketResponse] = None
        self._is_stopping = False
        self._unavailable_logged = False
        self._entities = {}  # local entity_id -> remote entity_id
        self._cameras = {}  # remote entity_id -> RemoteCamera
        self._issues = set()  # local ids of the mirrored remote repairs
        self.add_cameras = None  # set by the camera platform
        self._all_entity_names = set()
        self._handlers = {}  # one reply each, released when it arrives
        self._event_handlers = {}  # subscriptions, kept until disconnect
        self._remove_listener = None
        self.proxy_services = ProxyServices(hass, config_entry, self)

        self.set_connection_state(STATE_CONNECTING)

        self.__id = 1

    def _prefixed_entity_id(self, entity_id):
        if self._entity_prefix:
            domain, object_id = split_entity_id(entity_id)
            object_id = self._entity_prefix + object_id
            entity_id = domain + "." + object_id
            return entity_id
        return entity_id

    def _prefixed_entity_friendly_name(self, entity_friendly_name):
        if (self._entity_friendly_name_prefix
            and entity_friendly_name.startswith(self._entity_friendly_name_prefix)
            == False):
            entity_friendly_name = (self._entity_friendly_name_prefix + 
                                    entity_friendly_name)
            return entity_friendly_name
        return entity_friendly_name

    def _full_picture_url(self, url):
        if re.match(r"^https?://", url):
            return url

        baseURL = "%s://%s:%s" % (
            "https" if self._secure else "http",
            self._entry.data[CONF_HOST],
            self._entry.data[CONF_PORT],
        )
        if url.startswith(baseURL):
            return url
        
        url = baseURL + url
        return url
 
    async def async_api(self, method, path, **kwargs):
        """Call the REST API of the remote instance, None if it fails."""
        session = async_get_clientsession(self._hass, self._verify_ssl)
        try:
            async with asyncio.timeout(10):
                response = await session.request(
                    method,
                    self._full_picture_url(path),
                    headers={"Authorization": f"Bearer {self._access_token}"},
                    **kwargs,
                )
                response.raise_for_status()
                if response.content_type == "application/json":
                    return await response.json()
                return await response.read()
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.debug("remote %s %s failed: %s", method, path, err)
            return None

    async def async_fix_issue(self, domain, issue_id):
        """Run a remote repair that only asks for confirmations, False otherwise."""
        result = await self.async_api(
            "post", "/api/repairs/issues/fix", json={"handler": domain, "issue_id": issue_id}
        )
        for _ in range(5):  # a confirmation, rarely two
            if not result or result.get("type") != "form" or result.get("data_schema"):
                break
            result = await self.async_api(
                "post", f"/api/repairs/issues/fix/{result['flow_id']}", json={}
            )
        if result and result.get("type") == "form":
            # it needs answers: leave it to the remote instance
            await self.async_api("delete", f"/api/repairs/issues/fix/{result['flow_id']}")
        return bool(result) and result.get("type") == "create_entry"

    async def _async_list_issues(self, message=None):
        """List the remote repairs; also called on each change of the remote list."""
        if message is None or message["type"] == "event":
            await self.call(self._got_issues, "repairs/list_issues")

    async def _got_issues(self, message):
        if not message.get("success"):
            return  # the token of a non-admin user cannot list them
        issues = [i for i in message["result"]["issues"] if not i["ignored"]]
        if not issues:
            self._mirror_issues(issues, {})
            return
        await self.call(
            lambda reply: self._mirror_issues(
                issues, (reply.get("result") or {}).get("resources", {})
            ),
            "frontend/get_translations",
            language=self._hass.config.language,
            category="issues",
            integration=sorted({i["issue_domain"] or i["domain"] for i in issues}),
        )

    @callback
    def _mirror_issues(self, issues, texts):
        """Show the remote repairs here, translated by the remote instance."""
        mirrored = set()
        for issue in issues:
            key = (
                f"component.{issue['issue_domain'] or issue['domain']}"
                f".issues.{issue['translation_key']}"
            )

            def text(part, key=key, placeholders=issue["translation_placeholders"] or {}):
                value = texts.get(f"{key}.{part}", "")
                for name, sub in placeholders.items():
                    value = value.replace(f"{{{name}}}", str(sub))
                return value

            issue_id = f"{self._entry.entry_id}_{issue['domain']}_{issue['issue_id']}"
            mirrored.add(issue_id)
            ir.async_create_issue(
                self._hass,
                DOMAIN,
                issue_id,
                data={
                    "entry_id": self._entry.entry_id,
                    "domain": issue["domain"],
                    "issue_id": issue["issue_id"],
                },
                is_fixable=issue["is_fixable"],
                learn_more_url=issue["learn_more_url"],
                severity=ir.IssueSeverity(issue["severity"]),
                translation_key=(
                    "remote_fixable_issue" if issue["is_fixable"] else "remote_issue"
                ),
                translation_placeholders={
                    "remote": self._entry.title,
                    "title": text("title") or issue["issue_id"],
                    "description": text("description"),
                },
            )
        for issue_id in self._issues - mirrored:
            ir.async_delete_issue(self._hass, DOMAIN, issue_id)
        self._issues = mirrored

    @callback
    def _update_camera(self, remote_entity_id, unique_id, state, attr):
        """Relay a remote camera as a local camera entity."""
        camera = self._cameras.get(remote_entity_id)
        if camera is None:
            # loaded by then: the camera platform is set up before the link
            from .camera import RemoteCamera

            camera = RemoteCamera(self, remote_entity_id, unique_id)
            self._cameras[remote_entity_id] = camera
            camera.async_update_from_remote(state, attr)
            self.add_cameras([camera])
            return
        camera.async_update_from_remote(state, attr)

    @callback
    def async_start_task(self, coro):
        """Run coro as a task of the config entry: cancelled when it unloads."""
        self._entry.async_create_background_task(
            self._hass, coro, f"remote_homeassistant {self._entry.title}"
        )

    @callback
    def _log_unavailable(self, err):
        """Log the first failure of an outage only, not every retry."""
        if self._unavailable_logged:
            _LOGGER.debug("remote instance still unavailable: %s", err)
            return
        self._unavailable_logged = True
        _LOGGER.warning(
            "remote instance %s unavailable, retrying every %s seconds: %s",
            self._entry.data[CONF_HOST],
            RECONNECT_INTERVAL,
            str(err) or type(err).__name__,
        )

    def set_connection_state(self, state):
        """Change current connection state."""
        signal = f"remote_homeassistant_{self._entry.unique_id}"
        async_dispatcher_send(self._hass, signal, state)

    @callback
    def _get_url(self):
        """Get url to connect to."""
        return "%s://%s:%s/api/websocket" % (
            "wss" if self._secure else "ws",
            self._entry.data[CONF_HOST],
            self._entry.data[CONF_PORT],
        )

    async def async_connect(self):
        """Connect to remote home-assistant websocket..."""

        async def _async_instance_get_info():
            """Fetch discovery info from remote instance."""
            try:
                return await async_get_discovery_info(
                    self._hass,
                    self._entry.data[CONF_HOST],
                    self._entry.data[CONF_PORT],
                    self._secure,
                    self._access_token,
                    self._verify_ssl,
                )
            except UnsupportedVersion:
                _LOGGER.error("Unsupported version, at least 0.111 is required.")
            except (OSError, HomeAssistantError) as err:
                self._log_unavailable(err)
            except Exception:
                _LOGGER.exception("failed to fetch instance info")
            return None

        @callback
        def _async_instance_id_match(info):
            """Verify if remote instance id matches the expected id."""
            if not info:
                return False
            if info and info["uuid"] != self._entry.unique_id:
                _LOGGER.error(
                    "instance id not matching: %s != %s",
                    info["uuid"],
                    self._entry.unique_id,
                )
                return False
            return True

        url = self._get_url()

        session = async_get_clientsession(self._hass, self._verify_ssl)
        self.set_connection_state(STATE_CONNECTING)

        while not self._is_stopping:
            info = await _async_instance_get_info()

            # Verify we are talking to correct instance
            if not _async_instance_id_match(info):
                self.set_connection_state(STATE_RECONNECTING)
                await asyncio.sleep(RECONNECT_INTERVAL)
                continue

            try:
                _LOGGER.info("Connecting to %s", url)
                self._connection = await session.ws_connect(
                    url, max_msg_size=self._max_msg_size, heartbeat=HEARTBEAT_INTERVAL
                )
            except aiohttp.client_exceptions.ClientError as err:
                self._log_unavailable(err)
                self.set_connection_state(STATE_RECONNECTING)
                await asyncio.sleep(RECONNECT_INTERVAL)
            else:
                _LOGGER.info("Connected to home-assistant websocket at %s", url)
                self._unavailable_logged = False
                break
        else:
            return

        device_registry = dr.async_get(self._hass)
        device_registry.async_get_or_create(
            config_entry_id=self._entry.entry_id,
            identifiers={(DOMAIN, f"remote_{self._entry.unique_id}")},
            name=info.get("location_name"),
            manufacturer="Home Assistant",
            model=info.get("installation_type"),
            sw_version=info.get("ha_version"),
        )

        self.async_start_task(self._recv())

    async def async_stop(self):
        """Close connection."""
        self._is_stopping = True
        if self._connection is not None:
            await self._connection.close()
        for entity in self._entities:
            self._hass.states.async_remove(entity)
        self._entities = {}
        for issue_id in self._issues:
            ir.async_delete_issue(self._hass, DOMAIN, issue_id)
        self._issues = set()
        await self.proxy_services.unload()

    def _next_id(self):
        _id = self.__id
        self.__id += 1
        return _id

    async def call(self, handler, message_type, **extra_args) -> None:
        connection = self._connection
        if connection is None:
            _LOGGER.error("No remote websocket connection")
            return

        _id = self._next_id()
        if message_type == "subscribe_events":
            self._event_handlers[_id] = handler
        else:
            self._handlers[_id] = handler
        try:
            await connection.send_json(
                {"id": _id, "type": message_type, **extra_args}
            )
        except aiohttp.client_exceptions.ClientError as err:
            _LOGGER.error("remote websocket connection closed: %s", err)
            self._handlers.pop(_id, None)
            # _recv sees the close and reconnects, so it happens only once
            await connection.close()

    @callback
    def async_entity_renamed(self, event):
        """Move a relayed entity renamed in the local entity registry."""
        old_entity_id = event.data.get("old_entity_id")
        if event.data["action"] != "update" or old_entity_id not in self._entities:
            return
        entity_id = event.data["entity_id"]
        self._entities[entity_id] = self._entities.pop(old_entity_id)
        if self._entities[entity_id] in self._cameras:
            return  # a real entity: its platform moves the state
        if state := self._hass.states.get(old_entity_id):
            self._hass.states.async_remove(old_entity_id)
            self._hass.states.async_set(entity_id, state.state, state.attributes)

    async def _disconnected(self):
        # Keep relayed entities, as unavailable, until the remote lists them again
        for entity in self._entities:
            if state := self._hass.states.get(entity):
                self._hass.states.async_set(entity, STATE_UNAVAILABLE, state.attributes)
        if self._remove_listener is not None:
            self._remove_listener()

        self.set_connection_state(STATE_DISCONNECTED)
        self._connection = None
        self._remove_listener = None
        self._handlers.clear()
        self._event_handlers.clear()
        self._all_entity_names = set()
        if not self._is_stopping:
            self.async_start_task(self.async_connect())

    async def _recv(self):
        while self._connection is not None and not self._connection.closed:
            try:
                data = await self._connection.receive()
            except aiohttp.client_exceptions.ClientError as err:
                _LOGGER.error("remote websocket connection closed: %s", err)
                break

            if not data:
                break

            if data.type in (
                aiohttp.WSMsgType.CLOSE,
                aiohttp.WSMsgType.CLOSED,
                aiohttp.WSMsgType.CLOSING,
            ):
                _LOGGER.debug("websocket connection is closing")
                break

            if data.type == aiohttp.WSMsgType.ERROR:
                _LOGGER.warning("websocket connection lost: %s", data.data)
                if getattr(data.data, "code", None) == aiohttp.WSCloseCode.MESSAGE_TOO_BIG:
                    _LOGGER.error(f"please consider increasing message size with `{CONF_MAX_MSG_SIZE}`")
                break

            try:
                message = data.json()
            except (TypeError, ValueError) as err:
                _LOGGER.error("could not decode data (%s) as json: %s", data, err)
                break

            if message is None:
                break

            _LOGGER.debug("received: %s", message)

            # One bad message must not stop the loop, or nothing reconnects
            try:
                if message["type"] == api.TYPE_AUTH_OK:
                    self.set_connection_state(STATE_CONNECTED)
                    await self._init()

                elif message["type"] == api.TYPE_AUTH_REQUIRED:
                    if self._access_token:
                        json_data = {"type": api.TYPE_AUTH, "access_token": self._access_token}
                    else:
                        _LOGGER.error("Access token required, but not provided")
                        self.set_connection_state(STATE_AUTH_REQUIRED)
                        return
                    try:
                        await self._connection.send_json(json_data)
                    except Exception as err:
                        _LOGGER.error("could not send data to remote connection: %s", err)
                        break

                elif message["type"] == api.TYPE_AUTH_INVALID:
                    _LOGGER.error("Auth invalid, check your access token")
                    self.set_connection_state(STATE_AUTH_INVALID)
                    await self._connection.close()
                    return

                else:
                    handler = self._handlers.pop(
                        message["id"], None
                    ) or self._event_handlers.get(message["id"])
                    if handler is not None:
                        if inspect.iscoroutinefunction(handler):
                            await handler(message)
                        else:
                            handler(message)
            except Exception:
                _LOGGER.exception("error while handling message: %s", message)

        await self._disconnected()

    async def _init(self):
        async def forward_event(event):
            """Send local event to remote instance.

            The affected entity_id has to originate from that remote instance,
            otherwise the event is discarded.
            """
            event_data = event.data
            service_data = event_data["service_data"]

            if not service_data:
                return

            entity_ids = service_data.get("entity_id", None)

            if not entity_ids:
                return

            if isinstance(entity_ids, str):
                entity_ids = (entity_ids,)

            entity_ids = [
                self._entities[entity_id.lower()]
                for entity_id in entity_ids
                if entity_id.lower() in self._entities
            ]

            if not entity_ids:
                return

            event_data = copy.deepcopy(event_data)
            event_data["service_data"]["entity_id"] = entity_ids

            # Remove service_call_id parameter - websocket API
            # doesn't accept that one
            event_data.pop("service_call_id", None)

            _id = self._next_id()
            data = {"id": _id, "type": event.event_type, **event_data}

            _LOGGER.debug("forward event: %s", data)
            
            connection = self._connection
            if connection is None:
                _LOGGER.error("There is no remote connecion to send send data to")
                return

            def report_refusal(message):
                if message.get("success", True):
                    return
                error = message.get("error") or {}
                text = (
                    f"{data['domain']}.{data['service']} on {', '.join(entity_ids)}: "
                    f"{error.get('message', error)}"
                )
                _LOGGER.warning("%s refused %s", self._entry.title, text)
                persistent_notification.async_create(
                    self._hass,
                    text,
                    title=f"{self._entry.title} refused a command",
                    notification_id=f"{DOMAIN}_{self._entry.entry_id}_refused",
                )

            self._handlers[_id] = report_refusal
            try:
                await connection.send_json(data)
            except Exception as err:
                _LOGGER.error("could not send data to remote connection: %s", err)
                self._handlers.pop(_id, None)
                # _recv sees the close and reconnects, so it happens only once
                await connection.close()

        def state_changed(entity_id, state, attr):
            """Publish remote state change on local instance."""
            remote_entity_id = entity_id
            domain, _object_id = split_entity_id(entity_id)

            self._all_entity_names.add(entity_id)

            if entity_id in self._blacklist_e or domain in self._blacklist_d:
                return

            if (
                (self._whitelist_e or self._whitelist_d)
                and entity_id not in self._whitelist_e
                and domain not in self._whitelist_d
            ):
                return

            for f in self._filter:
                if f[CONF_ENTITY_ID] and not f[CONF_ENTITY_ID].match(entity_id):
                    continue
                if f[CONF_UNIT_OF_MEASUREMENT]:
                    if CONF_UNIT_OF_MEASUREMENT not in attr:
                        continue
                    if f[CONF_UNIT_OF_MEASUREMENT] != attr[CONF_UNIT_OF_MEASUREMENT]:
                        continue
                try:
                    if f[CONF_BELOW] and float(state) < f[CONF_BELOW]:
                        _LOGGER.info(
                            "%s: ignoring state '%s', because below '%s'",
                            entity_id,
                            state,
                            f[CONF_BELOW],
                        )
                        return
                    if f[CONF_ABOVE] and float(state) > f[CONF_ABOVE]:
                        _LOGGER.info(
                            "%s: ignoring state '%s', because above '%s'",
                            entity_id,
                            state,
                            f[CONF_ABOVE],
                        )
                        return
                except ValueError:
                    pass

            entity_id = self._prefixed_entity_id(entity_id)

            # Add local unique id
            domain, object_id = split_entity_id(entity_id)
            attr['unique_id'] = f"{self._entry.unique_id[:16]}_{entity_id}"
            entity_registry = er.async_get(self._hass)
            # The registry has the final say: the id may be taken, or renamed here
            entity_id = entity_registry.async_get_or_create(
                domain=domain,
                platform='remote_homeassistant',
                unique_id=attr['unique_id'],
                suggested_object_id=object_id,
                config_entry=self._entry,
            ).entity_id

            # Add local customization data
            if DATA_CUSTOMIZE in self._hass.data:
                attr.update(self._hass.data[DATA_CUSTOMIZE].get(entity_id))

            for attrId, value in attr.items():
                if attrId == "friendly_name":
                    attr[attrId] = self._prefixed_entity_friendly_name(value)
                if attrId == "entity_picture":
                    attr[attrId] = self._full_picture_url(value)

            self._entities[entity_id] = remote_entity_id
            if domain == "camera" and self.add_cameras is not None:
                self._update_camera(remote_entity_id, attr["unique_id"], state, attr)
                return
            self._hass.states.async_set(entity_id, state, attr)

        def fire_event(message):
            """Publish remote event on local instance."""
            if message["type"] == "result":
                return

            if message["type"] != "event":
                return

            if message["event"]["event_type"] == "state_changed":
                data = message["event"]["data"]
                entity_id = data["entity_id"]
                if not data["new_state"]:
                    # entity was removed in the remote instance
                    self._all_entity_names.discard(entity_id)
                    for local_id, remote_id in list(self._entities.items()):
                        if remote_id == entity_id:
                            del self._entities[local_id]
                            self._hass.states.async_remove(local_id)
                    return

                state = data["new_state"]["state"]
                attr = data["new_state"]["attributes"]
                state_changed(entity_id, state, attr)
            else:
                event = message["event"]
                self._hass.bus.async_fire(
                    event_type=event["event_type"],
                    event_data=event["data"],
                    context=Context(
                        id=event["context"].get("id"),
                        user_id=event["context"].get("user_id"),
                        parent_id=event["context"].get("parent_id"),
                    ),
                    origin=EventOrigin.remote,
                )

        def got_states(message):
            """Called when list of remote states is available."""
            for entity in message["result"]:
                entity_id = entity["entity_id"]
                state = entity["state"]
                attributes = entity["attributes"]
                for attr, value in attributes.items():
                    if attr == "friendly_name":
                        attributes[attr] = self._prefixed_entity_friendly_name(value)
                    if attr == "entity_picture":
                        attributes[attr] = self._full_picture_url(value)

                state_changed(entity_id, state, attributes)

            # Relayed before a drop, but removed from the remote since
            remote_ids = {entity["entity_id"] for entity in message["result"]}
            for local_id, remote_id in list(self._entities.items()):
                if remote_id not in remote_ids:
                    del self._entities[local_id]
                    self._hass.states.async_remove(local_id)

        self._remove_listener = self._hass.bus.async_listen(
            EVENT_CALL_SERVICE, forward_event
        )

        for event in self._subscribe_events:
            await self.call(fire_event, "subscribe_events", event_type=event)

        await self.call(got_states, "get_states")

        await self.call(
            self._async_list_issues,
            "subscribe_events",
            event_type=ir.EVENT_REPAIRS_ISSUE_REGISTRY_UPDATED,
        )
        await self._async_list_issues()

        await self.proxy_services.load()
