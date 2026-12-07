"""The websocket link to a remote instance, and the states it relays."""
from __future__ import annotations
import asyncio
from typing import Optional
import copy
import fnmatch
import ipaddress
import logging
import re
import traceback
from collections import Counter, deque
from contextlib import suppress

import aiohttp
import yarl
from aiohttp import ClientWebSocketResponse
import homeassistant.components.websocket_api.auth as api
try:
    from homeassistant.core_config import DATA_CUSTOMIZE
except (ModuleNotFoundError, ImportError):
    # hass 2024.10 or older
    from homeassistant.config import DATA_CUSTOMIZE
from homeassistant.const import (CONF_ABOVE, CONF_ACCESS_TOKEN, CONF_BELOW,
                                 CONF_ENTITY_ID, CONF_HOST, CONF_PORT,
                                 CONF_UNIT_OF_MEASUREMENT, CONF_VERIFY_SSL,
                                 EVENT_CALL_SERVICE, EVENT_HOMEASSISTANT_STOP,
                                 EVENT_STATE_CHANGED, STATE_UNAVAILABLE)
from homeassistant.config_entries import SOURCE_IMPORT
from homeassistant.core import Context, EventOrigin, callback, split_entity_id
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util

from .const import (CONF_ENTITY_FRIENDLY_NAME_PREFIX, CONF_ENTITY_PREFIX,
                    CONF_EXCLUDE_DOMAINS, CONF_EXCLUDE_ENTITIES, CONF_FILTER,
                    CONF_INCLUDE_DOMAINS, CONF_INCLUDE_ENTITIES,
                    CONF_MAX_MSG_SIZE, CONF_SECURE, CONF_SUBSCRIBE_EVENTS,
                    DEFAULT_MAX_MSG_SIZE, DOMAIN, LIST_TIMEOUT, SERVICE_CALL_LIMIT)
from .proxy_services import ProxyServices
from .rest_api import InvalidAuth, UnsupportedVersion, async_get_discovery_info

_LOGGER = logging.getLogger(__name__)

STATE_INIT = "initializing"
STATE_CONNECTING = "connecting"
STATE_CONNECTED = "connected"
STATE_AUTH_INVALID = "auth_invalid"
STATE_AUTH_REQUIRED = "auth_required"
STATE_RECONNECTING = "reconnecting"
STATE_DISCONNECTED = "disconnected"

RETRY_DELAY = 10
# aiohttp pings the remote this often when nothing came in, and closes the link when the pong
# does not come back within half of it: a silent link is seen in 45 s. Slow links (4G) answer
# late, the 5 s of 4.6 cut them about ten times a day.
HEARTBEAT = 30
CALL_TIMEOUT = 30  # an answer to a command


class _LinkError(Exception):
    """An expected failure of one connection attempt: retried."""

    def __init__(self, event, detail, message):
        super().__init__(message)
        self.event = event
        self.detail = detail


class NoAnswer(HomeAssistantError):
    """Sent, but the remote did not answer in time: the action may still be running there."""


class _AuthFailed(Exception):
    """The remote refuses the token: more attempts could get this instance banned by the remote."""

INTERNALLY_USED_EVENTS = [EVENT_STATE_CHANGED]

_IP_CANDIDATE = re.compile(r"(?<![^\W_])[0-9A-Fa-f:.]{3,}(?![^\W_])")  # not inside a word ("routines::certificate"), but after "_": host_10.0.0.1
_URL_HOST = re.compile(r"(?<=://)[\w.-]+")  # aiohttp follows redirects: the URL in an error can be another name
_IP_IN_ID = re.compile(r"(?<![A-Za-z0-9])\d{1,3}(?:_\d{1,3}){3}(?![A-Za-z0-9])")  # binary_sensor.192_168_1_10


def describe_error(err, host, _seen=frozenset()):
    """An error as text for logs and diagnostics, without the remote's address.

    Users paste these lines in public issues. Called from error handlers of the
    connection loop: it must never raise.
    """
    if isinstance(err, BaseException):
        try:
            message = str(err)
        except Exception:  # pylint: disable=broad-except
            message = ""  # some aiohttp errors cannot print themselves
        text = f"{type(err).__name__}: {message}" if message else type(err).__name__
        seen = _seen | {id(err)}  # a cause chain can loop
        cause = err.__cause__
        if cause is not None and id(cause) not in seen and (cause := describe_error(cause, None, seen)) not in text:
            text += f" ({cause})"  # CannotConnect alone says neither DNS, refusal nor timeout
    else:
        text = str(err)
    if host:
        names = {host}
        with suppress(UnicodeError):
            names.add(host.encode("idna").decode())
        with suppress(UnicodeError, ValueError):
            names.add(yarl.URL.build(scheme="http", host=host).raw_host)  # the spelling aiohttp writes
        for name in names:
            if "." in name:  # with its subdomains: login.ha.example.org
                pattern = rf"(?<![\w.-])(?:[\w-]+\.)*{re.escape(name)}(?![\w-])"
            elif re.search(r"[-\d]", name):  # nas-dupont, ha2: no word of a sentence
                pattern = rf"(?<![\w.-]){re.escape(name)}(?![\w-])"
            else:  # a plain name is also a word ("Server disconnected"): only where a host stands
                bare = re.escape(name)
                pattern = rf"(?<![\w.-]){bare}(?=:\d)|(?<=://){bare}(?![\w-])|(?<=['\"]){bare}(?=['\"])"
            text = re.sub(pattern, "<host>", text, flags=re.IGNORECASE)
    text = _URL_HOST.sub("<host>", text)

    def _hide(match):
        candidate = match.group()
        for value in (candidate, candidate.rstrip("."), candidate.rsplit(":", 1)[0]):
            if _is_ip(value):
                return "<ip>" + candidate[len(value):]
        return candidate

    text = _IP_IN_ID.sub(lambda m: "<ip>" if _is_ip(m.group().replace("_", ".")) else m.group(), text)
    return _IP_CANDIDATE.sub(_hide, text)


def _frames(err):
    """Where an unexpected error was raised: file, line and code only, no values (they can hold states)."""
    return "\n" + "".join(traceback.format_tb(err.__traceback__))


def _is_ip(value):
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True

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
        self._task = None
        self._failing = False  # an outage is logged once, then at debug level
        self._unsent_logged = False  # same for the commands it could not send during the outage
        self._is_stopping = False
        self._entities = set()
        self._all_entity_names = set()
        self._pending = {}  # message id -> future of its answer
        self._subscriptions = {}  # message id -> handler of the events of a subscription
        self._remove_listener = None
        self._remove_stop_listener = None
        self.proxy_services = ProxyServices(hass, config_entry, self)
        self.cameras = {}  # remote entity_id -> RemoteCamera
        self.add_cameras = None  # set by the camera platform; None: cameras stay plain states

        # Logs name the remote by this, not by its title (its location name) or address.
        self.log_name = f"remote {config_entry.entry_id[-6:]}"
        # Read by the diagnostics: the last link events, with their reason.
        self.state = None
        self.remote_info = None
        self.remote_info_time = None
        self.history = deque(maxlen=20)
        self.event_counts = Counter()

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
        # Somehow the icon url can be an array of urls, in that case use the first in the array
        if isinstance(url, list):
            url = url[0] if url else None
        if not isinstance(url, str):
            return url  # None (#315) or anything else: keep as is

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
 
    async def async_fetch(self, path, params=None):
        """GET path from the remote instance with the link's token: (body, content type), (None, None) if it fails."""
        session = async_get_clientsession(self._hass, self._verify_ssl)
        try:
            async with asyncio.timeout(10):
                response = await session.get(
                    self._full_picture_url(path),
                    params=params,
                    headers={"Authorization": f"Bearer {self._access_token}"},
                )
                response.raise_for_status()
                return await response.read(), response.content_type
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.debug("could not fetch %s from %s: %s", path, self.log_name, self._describe(err))
            return None, None

    async def async_call_service(self, domain, service, entity_id):
        """Call a service on the remote instance for one of its entities; raise its refusal."""
        message = await self.call("call_service", timeout=SERVICE_CALL_LIMIT, domain=domain, service=service,
                                  service_data={"entity_id": entity_id})
        if not message.get("success", True):
            raise HomeAssistantError((message.get("error") or {}).get("message") or "refused by the remote")

    @callback
    def _update_camera(self, remote_entity_id, entity_id, unique_id, state, attr):
        """Relay a remote camera as a local camera entity."""
        camera = self.cameras.get(remote_entity_id)
        if camera is None:
            from .camera import RemoteCamera  # loaded: the platform is set up before the link

            self._keep_camera_id(entity_id, unique_id)
            camera = self.cameras[remote_entity_id] = RemoteCamera(self, remote_entity_id, unique_id)
            camera.async_update_from_remote(state, attr)
            self.add_cameras([camera])
            return
        camera.async_update_from_remote(state, attr)

    @callback
    def _keep_camera_id(self, entity_id, unique_id):
        """Keep the id 4.6 wrote the camera state to, even when its registry entry says `_2`."""
        registry = er.async_get(self._hass)
        registered_id = registry.async_get_entity_id("camera", DOMAIN, unique_id)
        if registered_id in (None, entity_id) or registry.async_get(registered_id).config_entry_id is not None:
            return  # new, already right, or set up by 4.7 (where the user may have renamed it)
        try:
            registry.async_update_entity(registered_id, new_entity_id=entity_id)
            return
        except ValueError:
            pass
        holder = registry.async_get(entity_id)
        state = self._hass.states.get(entity_id)
        if (holder is not None and holder.platform == DOMAIN and holder.config_entry_id is None
                and (state is None or state.attributes.get("restored"))):
            # Left by an older registration of this remote (reinstalled since: new instance ID); 4.6 wrote here.
            registry.async_remove(entity_id)
            with suppress(ValueError):
                registry.async_update_entity(registered_id, new_entity_id=entity_id)
                return
        _LOGGER.warning(
            "%s: camera shown as %s, because %s belongs to another entity",
            self.log_name, self._describe(registered_id), self._describe(entity_id),
        )

    def set_connection_state(self, state):
        """Change current connection state."""
        self.state = state
        signal = f"remote_homeassistant_{self._entry.unique_id}"
        async_dispatcher_send(self._hass, signal, state)

    def _describe(self, err):
        return describe_error(err, self._entry.data[CONF_HOST])

    def _note(self, event, detail=None):
        """Remember a link event for the diagnostics."""
        item = {"time": dt_util.utcnow().isoformat(timespec="seconds"), "event": event}
        if detail is not None:
            item["detail"] = self._describe(detail)
        self.event_counts[event] += 1
        last = self.history[-1] if self.history else {}
        if (last.get("event"), last.get("detail")) == (event, item.get("detail")):
            return  # the same failure at each retry: keep the room for what came before
        self.history.append(item)

    @callback
    def _get_url(self):
        """Get url to connect to."""
        return "%s://%s:%s/api/websocket" % (
            "wss" if self._secure else "ws",
            self._entry.data[CONF_HOST],
            self._entry.data[CONF_PORT],
        )

    @callback
    def async_start(self):
        """Run the link in the background: a remote that is down must not delay Home Assistant's start."""

        async def _async_stop_handler(event):
            """Stop when Home Assistant is shutting down."""
            self._remove_stop_listener = None  # fired: the bus already dropped it
            await self.async_stop()

        self._remove_listener = self._hass.bus.async_listen(EVENT_CALL_SERVICE, self._forward_call)
        self._remove_stop_listener = self._hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop_handler)
        self._task = self._entry.async_create_background_task(
            self._hass, self._run(), f"{DOMAIN} link to {self.log_name}"
        )

    async def async_stop(self):
        """Close the link for good: the entry is unloaded, or Home Assistant stops."""
        self._is_stopping = True
        if self._remove_stop_listener is not None:
            self._remove_stop_listener()
            self._remove_stop_listener = None
        if self._remove_listener is not None:
            self._remove_listener()
            self._remove_listener = None
        if self._task is not None:
            self._task.cancel()
            await asyncio.wait([self._task])  # unlike awaiting it, keeps a cancellation of the caller
            self._task = None
        for entity in self._entities:
            self._hass.states.async_remove(entity)
        self._entities = set()
        await self.proxy_services.unload()

    async def _run(self):
        """Keep the link up until the entry is unloaded or the remote refuses the token."""
        while True:
            try:
                event, reason = "disconnected", await self._session()
                message = "link to %s lost: %s"
            except _AuthFailed:
                return
            except _LinkError as err:
                event, reason, message = err.event, err.detail, str(err)
            except Exception as err:  # pylint: disable=broad-except
                # A bug here must not end the link for good: nobody is on site to restart.
                event, reason, message = "error", err, "unexpected error on the link to %s: %s"
                if not self._failing:
                    _LOGGER.error("unexpected error on the link to %s: %s%s", self.log_name, self._describe(err), _frames(err))
            self._note(event, reason)
            # Once per outage, at info level (quality scale rule); a warning when the user must act.
            if self._failing:
                log = _LOGGER.debug
            elif event == "wrong_instance":
                log = _LOGGER.warning
            else:
                log = _LOGGER.info
            log(message + ("" if self._failing else f"; retrying every {RETRY_DELAY} seconds"),
                self.log_name, self._describe(reason))
            self._failing = True
            self.set_connection_state(STATE_RECONNECTING)
            await asyncio.sleep(RETRY_DELAY)

    async def _session(self):
        """One connection, from the discovery to the moment the link closes. Returns why it closed."""
        try:
            info = await async_get_discovery_info(
                self._hass,
                self._entry.data[CONF_HOST],
                self._entry.data[CONF_PORT],
                self._secure,
                self._access_token,
                self._verify_ssl,
            )
        except InvalidAuth as err:
            if str(err) == "HTTP 401":
                self._auth_failed(STATE_AUTH_INVALID, "auth_invalid")
            raise _LinkError("discovery_failed", err, "failed to fetch instance info from %s: %s") from err
        except UnsupportedVersion as err:
            raise _LinkError(
                "discovery_failed", err, "%s: unsupported version, at least 0.111 is required (%s)"
            ) from err
        except (OSError, TimeoutError) as err:
            raise _LinkError("discovery_failed", err, "failed to connect to %s: %s") from err
        except (aiohttp.ClientError, HomeAssistantError, ValueError) as err:
            # ValueError: a body that is not JSON (a proxy's error page)
            raise _LinkError("discovery_failed", err, "failed to fetch instance info from %s: %s") from err

        if info["uuid"] != self._entry.unique_id:
            raise _LinkError(
                "wrong_instance", None, "instance id not matching: another Home Assistant answers for %s%.0s"
            )
        self.remote_info = info
        self.remote_info_time = dt_util.utcnow().isoformat(timespec="seconds")

        session = async_get_clientsession(self._hass, self._verify_ssl)
        _LOGGER.debug("Connecting to %s", self.log_name)
        try:
            connection = await session.ws_connect(
                self._get_url(), max_msg_size=self._max_msg_size, heartbeat=HEARTBEAT
            )
        except (aiohttp.ClientError, OSError, TimeoutError) as err:
            raise _LinkError("connect_failed", err, "could not connect to %s: %s") from err

        init = None
        try:
            await self._authenticate(connection)
            self._connection = connection
            self._note("connected")
            _LOGGER.info("connected to %s", self.log_name)
            self._failing = self._unsent_logged = False
            self.set_connection_state(STATE_CONNECTED)
            dr.async_get(self._hass).async_get_or_create(
                config_entry_id=self._entry.entry_id,
                identifiers={(DOMAIN, f"remote_{self._entry.unique_id}")},  # named by the sensor, after the entry title
                manufacturer="Home Assistant",
                model=info.get("installation_type"),
                sw_version=info.get("ha_version"),
            )
            # Beside the receive loop: it waits for answers that loop hands out.
            init = self._entry.async_create_background_task(self._hass, self._init(), f"{DOMAIN} states of {self.log_name}")
            return await self._receive(connection)
        finally:
            if init is not None:
                init.cancel()
            was_connected = self._connection is not None
            self._connection = None
            self._subscriptions = {}
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(ConnectionError("the link closed"))
            self._pending = {}
            with suppress(Exception):
                await connection.close()
            if was_connected:
                self._lost()

    async def _authenticate(self, connection):
        try:
            message = await connection.receive_json(timeout=CALL_TIMEOUT)
            if message["type"] == api.TYPE_AUTH_REQUIRED:
                if not self._access_token:
                    self._auth_failed(STATE_AUTH_REQUIRED, "auth_required")
                await connection.send_json({"type": api.TYPE_AUTH, "access_token": self._access_token})
                message = await connection.receive_json(timeout=CALL_TIMEOUT)
        except (aiohttp.ClientError, OSError, TimeoutError, TypeError, ValueError, KeyError) as err:
            raise _LinkError("connect_failed", err, "could not log in to %s: %s") from err
        if message.get("type") == api.TYPE_AUTH_INVALID:
            self._auth_failed(STATE_AUTH_INVALID, "auth_invalid")
        if message.get("type") != api.TYPE_AUTH_OK:
            raise _LinkError("connect_failed", f"unexpected answer: {message.get('type')}", "could not log in to %s: %s")

    def _auth_failed(self, state, event):
        """Stop: more attempts could get this instance banned by the remote, and only the user can fix it."""
        self._note(event)
        self.set_connection_state(state)
        if self._entry.source == SOURCE_IMPORT:
            _LOGGER.error("%s refuses the access token: fix it in configuration.yaml, then call "
                          "remote_homeassistant.reload", self.log_name)
        else:
            _LOGGER.error("%s refuses the access token: enter a new one under Settings > Devices & services",
                          self.log_name)
            self._entry.async_start_reauth(self._hass)
        raise _AuthFailed

    async def _receive(self, connection):
        """Hand out the messages of the remote until the link closes. Returns why it closed."""
        while True:
            data = await connection.receive()

            if data.type in (
                aiohttp.WSMsgType.CLOSE,
                aiohttp.WSMsgType.CLOSED,
                aiohttp.WSMsgType.CLOSING,
            ):
                return f"{data.type.name.lower()}, code {connection.close_code}"

            if data.type == aiohttp.WSMsgType.ERROR:
                if isinstance(data.data, aiohttp.ServerTimeoutError):
                    self._note("heartbeat_timeout")
                if getattr(data.data, "code", None) == aiohttp.WSCloseCode.MESSAGE_TOO_BIG:
                    _LOGGER.error(f"please consider increasing message size with `{CONF_MAX_MSG_SIZE}`")
                return data.data

            if data.type != aiohttp.WSMsgType.TEXT:
                continue

            try:
                message = data.json()
                if _LOGGER.isEnabledFor(logging.DEBUG):  # can be turned on while connected
                    # Type and entity only: states hold locations, codes and other private data.
                    event = message.get("event") or {}
                    _LOGGER.debug(
                        "received %s %s %s",
                        message.get("type"),
                        event.get("event_type", ""),
                        describe_error((event.get("data") or {}).get("entity_id", ""), None),
                    )
                    if message.get("success") is False:
                        _LOGGER.debug("refused: %s", describe_error((message.get("error") or {}).get("message", ""), None))
                future = self._pending.pop(message.get("id"), None)
                if future is not None:
                    if not future.done():
                        future.set_result(message)
                elif (handler := self._subscriptions.get(message.get("id"))) is not None:
                    handler(message)
            except Exception as err:  # pylint: disable=broad-except
                # One message we cannot handle must not cost the link.
                self._note("message_ignored", err)
                _LOGGER.warning("%s: ignored a message it could not handle: %s", self.log_name, self._describe(err))

    def _next_id(self):
        _id = self.__id
        self.__id += 1
        return _id

    async def call(self, message_type, timeout=None, **extra_args) -> dict:
        """Send a command to the remote and return its answer.

        Raises HomeAssistantError at once when the link is down, or when no answer comes in time.
        """
        connection = self._connection
        if connection is None or connection.closed:
            raise HomeAssistantError(f"{self.log_name} is not connected")

        _id = self._next_id()
        future = self._pending[_id] = self._hass.loop.create_future()
        try:
            await connection.send_json({"id": _id, "type": message_type, **extra_args})
            async with asyncio.timeout(timeout or CALL_TIMEOUT):
                return await future
        except (aiohttp.ClientError, ConnectionError) as err:
            raise HomeAssistantError(f"{self.log_name} is not connected: {self._describe(err)}") from err
        except TimeoutError as err:
            raise NoAnswer(f"{self.log_name} did not answer") from err
        finally:
            self._pending.pop(_id, None)

    async def subscribe(self, handler, event_type):
        """Have handler called with each event of this type fired on the remote."""
        _id = self._next_id()
        self._subscriptions[_id] = handler
        future = self._pending[_id] = self._hass.loop.create_future()
        try:
            await self._connection.send_json({"id": _id, "type": "subscribe_events", "event_type": event_type})
            async with asyncio.timeout(CALL_TIMEOUT):
                message = await future
        finally:
            self._pending.pop(_id, None)
        if not message.get("success", True):
            # A token of a non-admin user only gets the events Home Assistant allows to everyone.
            self._subscriptions.pop(_id, None)
            _LOGGER.warning(
                "%s does not send the %s events: %s",
                self.log_name, event_type, self._describe((message.get("error") or {}).get("message", "")),
            )

    @callback
    def _lost(self):
        """The link dropped: keep the entities, unavailable with their attributes, until it is back."""
        if not self._is_stopping:  # unloaded: async_stop removes them
            for entity_id in self._entities:
                if (state := self._hass.states.get(entity_id)) is not None:
                    self._hass.states.async_set(entity_id, STATE_UNAVAILABLE, state.attributes)
        for camera in self.cameras.values():
            camera.async_set_unavailable()
        if not self._is_stopping:  # a reload or an options save is not a drop: automations watch this state
            self.set_connection_state(STATE_DISCONNECTED)

    async def _forward_call(self, event):
        """Send a local action to the remote instance.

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
            entity_ids = (entity_ids.lower(),)

        entities = {entity_id.lower() for entity_id in self._entities}

        entity_ids = entities.intersection(entity_ids)

        if not entity_ids:
            return

        if self._entity_prefix:

            def _remove_prefix(entity_id):
                domain, object_id = split_entity_id(entity_id)
                object_id = object_id.replace(self._entity_prefix.lower(), "", 1)
                return domain + "." + object_id

            entity_ids = {_remove_prefix(entity_id) for entity_id in entity_ids}

        event_data = copy.deepcopy(event_data)
        event_data["service_data"]["entity_id"] = list(entity_ids)

        # Remove service_call_id parameter - websocket API
        # doesn't accept that one
        event_data.pop("service_call_id", None)

        # Not the service data: it can hold alarm codes or messages.
        action = f"{event_data.get('domain')}.{event_data.get('service')}"
        targets = describe_error(", ".join(sorted(entity_ids)), None)
        _LOGGER.debug("forward %s to %s", action, targets)

        try:
            message = await self.call(event.event_type, **event_data)
        except NoAnswer:
            # Sent: the remote answers a call_service when the action ends, a long script answers late.
            _LOGGER.debug("%s for %s: no answer from %s yet, it may still be running", action, targets, self.log_name)
            return
        except HomeAssistantError as err:
            # Not queued: a command replayed hours later (a gate, a heater) is worse than a lost one.
            # Once per outage: an automation repeating every minute must not flood the log.
            log = _LOGGER.debug if self._unsent_logged else _LOGGER.warning
            self._unsent_logged = True
            log("%s for %s was not sent to %s: %s", action, targets, self.log_name, self._describe(err))
            return
        if not message.get("success", True):
            _LOGGER.warning(
                "%s refused %s for %s: %s",
                self.log_name, action, targets, self._describe((message.get("error") or {}).get("message", "")),
            )

    async def _init(self):
        def state_changed(entity_id, state, attr):
            """Publish remote state change on local instance."""
            if self._is_stopping:
                return  # unloaded: the entry's next connection relays it, cameras included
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
                    if f[CONF_BELOW] is not None and float(state) < f[CONF_BELOW]:
                        _LOGGER.debug(  # not the entity nor its value: logs end up in public issues
                            "%s: ignoring a state below '%s'",
                            self.log_name,
                            f[CONF_BELOW],
                        )
                        return
                    if f[CONF_ABOVE] is not None and float(state) > f[CONF_ABOVE]:
                        _LOGGER.debug(  # not the entity nor its value: logs end up in public issues
                            "%s: ignoring a state above '%s'",
                            self.log_name,
                            f[CONF_ABOVE],
                        )
                        return
                except ValueError:
                    pass

            entity_id = self._prefixed_entity_id(entity_id)

            # Add local unique id
            domain, object_id = split_entity_id(entity_id)
            attr['unique_id'] = f"{self._entry.unique_id[:16]}_{entity_id}"
            raw_friendly_name = attr.get("friendly_name")
            orig_name = (
                self._prefixed_entity_friendly_name(raw_friendly_name)
                if raw_friendly_name
                else object_id.replace("_", " ").title()
            )
            # A camera entity writes its own name, after customize: writing the remote's here too would make
            # the two alternate at every state change.
            if remote_entity_id not in self.cameras:
                er.async_get(self._hass).async_get_or_create(
                    domain=domain,
                    platform='remote_homeassistant',
                    unique_id=attr['unique_id'],
                    suggested_object_id=object_id,
                    original_name=orig_name,
                )

            # Add local customization data
            if DATA_CUSTOMIZE in self._hass.data:
                attr.update(self._hass.data[DATA_CUSTOMIZE].get(entity_id))

            for attrId, value in attr.items():
                if attrId == "friendly_name":
                    attr[attrId] = self._prefixed_entity_friendly_name(value)
                if attrId == "entity_picture":
                    attr[attrId] = self._full_picture_url(value)

            if domain == "camera" and self.add_cameras is not None:
                self._update_camera(remote_entity_id, entity_id, attr["unique_id"], state, attr)
                return
            self._entities.add(entity_id)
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
                    camera = self.cameras.pop(entity_id, None)
                    self._all_entity_names.discard(entity_id)  # the remote's own ID, as state_changed adds it
                    entity_id = self._prefixed_entity_id(entity_id)
                    # entity was removed in the remote instance
                    with suppress(ValueError, AttributeError, KeyError):
                        self._entities.remove(entity_id)
                    if camera is not None:
                        camera.async_remote_removed()
                    else:
                        self._hass.states.async_remove(entity_id)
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
            known = self._entities
            self._entities = set()
            self._all_entity_names = set()
            for gone in set(self.cameras) - {entity["entity_id"] for entity in message["result"]}:
                self.cameras.pop(gone).async_remote_removed()  # removed on the remote during a drop
            for entity in message["result"]:
                entity_id = entity["entity_id"]
                state = entity["state"]
                attributes = entity["attributes"]
                for attr, value in attributes.items():
                    if attr == "friendly_name":
                        attributes[attr] = self._prefixed_entity_friendly_name(value)
                    if attr == "entity_picture":
                        attributes[attr] = self._full_picture_url(value)

                try:
                    state_changed(entity_id, state, attributes)
                except Exception as err:  # pylint: disable=broad-except
                    # one entity we cannot relay must not hide the others
                    _LOGGER.warning("%s: could not relay an entity: %s", self.log_name, self._describe(err))
            for entity_id in known - self._entities:
                # kept as unavailable during the outage, gone from the remote (or filtered out) since
                self._hass.states.async_remove(entity_id)

        try:
            for event in self._subscribe_events:
                await self.subscribe(fire_event, event)
            states = await self.call("get_states", timeout=LIST_TIMEOUT)
            if not states.get("success", True):
                raise HomeAssistantError(f"get_states refused: {(states.get('error') or {}).get('message')}")
            got_states(states)
            await self.proxy_services.load()
        except (HomeAssistantError, TimeoutError, aiohttp.ClientError, ConnectionError) as err:
            # Connected without its states is worse than a retry: close, the loop reconnects.
            _LOGGER.debug("%s: could not read the states: %s", self.log_name, self._describe(err))
            if self._connection is not None:
                await self._connection.close()
        except Exception as err:  # pylint: disable=broad-except
            # A bug here must not cost the link: what was read so far keeps being relayed.
            self._note("error", err)
            _LOGGER.error("%s: unexpected error while reading the states and actions: %s%s",
                          self.log_name, self._describe(err), _frames(err))
