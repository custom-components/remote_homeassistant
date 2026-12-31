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
                                 EVENT_STATE_CHANGED, MATCH_ALL, STATE_UNAVAILABLE)
from homeassistant.config_entries import SOURCE_IMPORT
from homeassistant.core import Context, EventOrigin, callback, split_entity_id, valid_entity_id
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.instance_id import async_get as async_get_instance_id
from homeassistant.helpers.start import async_at_started
from homeassistant.util import dt as dt_util

from .const import (CONF_ENTITY_FRIENDLY_NAME_PREFIX, CONF_ENTITY_PREFIX,
                    CONF_FILTER, CONF_MAX_MSG_SIZE, CONF_RELAY_REPAIRS, CONF_SECURE, CONF_SUBSCRIBE_EVENTS,
                    DEFAULT_MAX_MSG_SIZE, DOMAIN, LIST_TIMEOUT, SERVICE_CALL_LIMIT)
from .entity_filter import NOWHERE, EntityFilter, placement
from .registry_ids import NO_ANSWER, RelayedIds
from .registry_metadata import RegistryMetadata
from .permissions import async_check_user
from .proxy_services import ProxyServices
from .rest_api import InvalidAuth, UnsupportedVersion, async_get_discovery_info, loads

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
_LINK_ERRORS = (HomeAssistantError, TimeoutError, aiohttp.ClientError, ConnectionError)  # the remote's, not a bug
METADATA_TIMEOUT = 10
SUGGESTED_PRECISION = "suggested_display_precision"  # in the "sensor" options of a registry entry
REPAIRS_EVENT = "repairs_issue_registry_updated"  # open to a non-admin token, like repairs/list_issues
ORIGINS_PER_CALL = 500  # about 1 KB each in the answer: a past loop can leave tens of thousands of entities (#320)
PLACEMENT_TURNS = 5  # reads of a registry that keeps changing, before a new entity is relayed all the same
MAX_REPAIRS = 200
MAX_REPAIR_TEXT = 10_000  # characters
MAX_PLACEHOLDER = 1000
REGISTRY_DELAY = 2  # a label set on a device changes its entities one by one: read the registries once after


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
# Targets of this instance: the same ID on the remote is another area, device, label or floor.
LOCAL_TARGETS = ("area_id", "device_id", "label_id", "floor_id")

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


def _is_sensor(entity_id):
    return entity_id.startswith("sensor.")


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
        self._verify_ssl = config_entry.data.get(CONF_VERIFY_SSL, True)
        self._access_token = config_entry.data.get(CONF_ACCESS_TOKEN)
        self._max_msg_size = config_entry.data.get(CONF_MAX_MSG_SIZE, DEFAULT_MAX_MSG_SIZE)

        self._entity_filter = EntityFilter(config_entry.options)
        self._placement = {}  # entity_id -> what the remote's registry tells of it, read when a filter uses it
        self._registry_task = None
        self._registry_changes = False  # a registry event not read yet
        self._placement_stale = False  # a registry event whose labels and areas are not applied yet
        # remote entity_id -> (state, attributes): new, waiting for its labels and area (#424) or its origin (#294)
        self._held = {}
        self._own_unique_ids = None  # how the unique IDs of this instance's entities start when a remote relays them
        self._unsure = set()  # held entities whose state does not tell their origin, to ask the remote's registry
        self._came_back = {}  # remote entity_id -> what its registry answered: relayed there from this instance?
        self._origin_task = None
        self._source_ids = {}  # remote entity_id -> id of its entry in the remote's registry, as it answered
        self._source_ids_asked = False  # once per connection, for the entries that do not know theirs
        self._metadata_asked = set()  # ids of the commands without an answer yet, even once it is too late for it
        self._metadata_too_big = 0  # times in a row
        self._origins_asked = False  # waiting for entries of the remote's registry
        self._origins_share = 1  # divides how many are asked for at a time
        self._moved = set()  # names given to another entity since the registries were read
        self._member_of = {}  # member -> the groups that had it, remote IDs; may tell of a group that no longer does
        self._appeared = set()  # local IDs that groups can give to another entity
        self._groups = {}  # the remote's groups -> their members, as named there
        self._list_received = False  # on this connection
        self._answered = set()  # held entities the remote's registry told about
        self._precisions = {}  # remote sensor -> the decimals the remote shows, until its entry here has them
        self._replaced = set()  # their entries may now be another entity's: renamed there, another took the name
        self._states_subscribed = False  # a registry refresh before would not know which way to resubscribe
        self._entities_subscription = None  # None: the remote sends every state_changed (before 2024.9)
        self._remote_states = {}  # entity_id -> (state, attributes) as the remote has them, to apply its changes
        self._repairs = set()  # ids of the remote's repairs shown here
        self._repairs_changes = False  # a change of the remote's repairs not read yet
        self._repairs_task = None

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
        self._registry_warned = False  # a remote too old for the label and area filters, said once
        self._is_stopping = False
        self._entities = set()
        self._written = set()  # IDs this link wrote a state to and has not removed, kept across reconnects
        self._before_outage = {}  # entity_id -> its last state before the outage, for the threshold filters
        self.ids = RelayedIds(hass, config_entry, self)
        self._left_to_local = set()  # local entity IDs a relayed state was not written to, logged once
        self._all_entity_names = set()
        self._pending = {}  # message id -> future of its answer
        self._on_answer = {}  # message id -> applies its result before the next message is handled
        self._subscriptions = {}  # message id -> handler of the events of a subscription
        self._remove_listener = None
        self._remove_stop_listener = None
        self._remove_registry_listener = None
        self.proxy_services = ProxyServices(hass, config_entry, self)
        self.registry_metadata = RegistryMetadata(hass, config_entry)
        self._metadata_task = None
        self._metadata_changes = False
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
        # What came through the link since it started: the remote's messages, and the camera images asked of it.
        self.bytes_received = Counter()

        self.set_connection_state(STATE_CONNECTING)

        self.__id = 1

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
        # The remote's brand icons need its own short-lived token (403): the main instance serves the same ones (#425)
        if url.startswith("/api/brands/"):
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
                # Bounded like a websocket message: a remote must not fill the memory of this instance.
                # 0 means no limit for the websocket (aiohttp), and entries added from discovery before 4.8 hold 0.
                limit = self._max_msg_size or DEFAULT_MAX_MSG_SIZE
                body = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    body += chunk
                    self.bytes_received["camera_images"] += len(chunk)
                    if len(body) > limit:
                        response.close()
                        _LOGGER.warning(
                            "%s: %s is larger than the maximum message size of %s bytes",
                            self.log_name, path, limit,
                        )
                        return None, None
                return bytes(body), response.content_type
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.debug("could not fetch %s from %s: %s", path, self.log_name, self._describe(err))
            return None, None

    async def _api(self, method, path, data=None):
        """Call the remote's REST API with the link's token: its JSON answer, None if it fails."""
        session = async_get_clientsession(self._hass, self._verify_ssl)
        try:
            async with asyncio.timeout(10):
                response = await session.request(
                    method, self._full_picture_url(path), json=data,
                    headers={"Authorization": f"Bearer {self._access_token}"},
                )
                response.raise_for_status()  # 401: not an administrator's token
                return await response.json()
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            _LOGGER.debug("could not %s %s on %s: %s", method, path, self.log_name, self._describe(err))
            return None

    async def async_fix_repair(self, domain, issue_id):
        """Run a repair of the remote that only asks for confirmations, as a restart: True once fixed."""
        result = await self._api("post", "/api/repairs/issues/fix", {"handler": domain, "issue_id": issue_id})
        for _ in range(5):  # a confirmation, rarely two
            if not result or result.get("type") != "form" or result.get("data_schema"):
                break
            result = await self._api("post", f"/api/repairs/issues/fix/{result['flow_id']}", {})
        if result and result.get("flow_id") and result.get("type") in ("form", "menu"):
            # it asks for answers: left to the remote, without a flow left open there
            await self._api("delete", f"/api/repairs/issues/fix/{result['flow_id']}")
        return bool(result) and result.get("type") == "create_entry"

    async def async_call_service(self, domain, service, entity_id):
        """Call a service on the remote instance for one of its entities; raise its refusal."""
        message = await self.call("call_service", timeout=SERVICE_CALL_LIMIT, domain=domain, service=service,
                                  service_data={"entity_id": entity_id})
        if not message.get("success", True):
            raise self.refused(message)

    def refused(self, message):
        """The error for an action the remote refused, with its reason."""
        reason = self._reason(message)
        return HomeAssistantError(reason, **self._translated("action_refused", error=str(reason)))

    def _translated(self, key, **placeholders):
        """What the frontend shows instead of the English message, which stays in the logs."""
        return {"translation_domain": DOMAIN, "translation_key": key,
                "translation_placeholders": {"remote": self._entry.title, **placeholders}}

    @callback
    def _update_camera(self, remote_entity_id, unique_id, state, attr):
        """Relay a remote camera as a local camera entity."""
        camera = self.cameras.get(remote_entity_id)
        if camera is None:
            from .camera import RemoteCamera  # loaded: the platform is set up before the link

            camera = self.cameras[remote_entity_id] = RemoteCamera(self, remote_entity_id, unique_id)
            camera.async_update_from_remote(state, attr)
            self.add_cameras([camera])
            return
        camera.async_update_from_remote(state, attr)

    @callback
    def _is_local_entity(self, entity_id):
        """Return whether an entity of this instance, not a relayed one, has this ID."""
        entry = er.async_get(self._hass).async_get(entity_id.lower())  # a prefix can hold capitals, the registry has none
        if entry is not None:
            return entry.platform != DOMAIN
        # a state this link wrote stays relayed, even once its registry entry is renamed or deleted
        return entity_id not in self._written and self._hass.states.get(entity_id) is not None

    def all_remotes(self):
        """The links of this instance, this one included."""
        remotes = (getattr(entry, "runtime_data", None) for entry in self._hass.config_entries.async_entries(DOMAIN))
        return {remote for remote in remotes if isinstance(remote, RemoteConnection)} | {self}

    @callback
    def remove_state(self, entity_id):
        """Free an ID this link wrote to, or that only has the state Home Assistant restored. Returns ours."""
        state = self._hass.states.get(entity_id)
        ours = entity_id in self._entities
        if state is not None and (ours or entity_id in self._written or state.attributes.get("restored")):
            self._hass.states.async_remove(entity_id)
        self.leave_id(entity_id)
        return state if ours else None

    @callback
    def leave_id(self, entity_id):
        self._entities.discard(entity_id)
        self._written.discard(entity_id)

    @callback
    def write_state(self, entity_id, state):
        self._appeared.add(entity_id)
        self._name_in_groups()
        self._entities.add(entity_id)
        self._written.add(entity_id)
        self._hass.states.async_set(entity_id, state.state, state.attributes)

    @callback
    def move_state(self, old, new):
        """The user renamed an entity; a camera moves its own state."""
        if self._is_stopping:
            return
        for entity_id in self._entities:  # the groups it is in
            if not entity_id.startswith("group.") or (group := self._hass.states.get(entity_id)) is None:
                continue
            members = group.attributes.get("entity_id")
            if isinstance(members, (list, tuple)) and old in members:
                self._hass.states.async_set(entity_id, group.state, {
                    **group.attributes, "entity_id": [new if member == old else member for member in members]})
        if (state := self.remove_state(old)) is None:
            return
        if (there := self._hass.states.get(new)) is None or there.attributes.get("restored"):
            self.write_state(new, state)
        if (before := self._before_outage.pop(old, None)) is not None:
            self._before_outage[new] = before

    @callback
    def _follow_late(self, _hass):
        if not self._is_stopping and self.ids.follow_late() and self._connection is not None and self._states_subscribed:
            self.relay_again()  # the groups they are in

    @callback
    def _registry_entry_updated(self, event):
        if (old := event.data.get("old_entity_id")) is not None:
            entry = er.async_get(self._hass).async_get(event.data["entity_id"])
            if entry is not None:
                self.ids.renamed(entry.id, old)
        elif event.data["action"] == "remove" and event.data["entity_id"] in self._entities:
            self.ids.deleted(event.data["entity_id"])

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
        self._remove_registry_listener = self._hass.bus.async_listen(
            er.EVENT_ENTITY_REGISTRY_UPDATED, self._registry_entry_updated)
        # Not removed: unloaded while Home Assistant tells it has started, that would write an error to the log
        async_at_started(self._hass, self._follow_late)
        self._task = self._entry.async_create_background_task(
            self._hass, self._run(), f"{DOMAIN} link to {self.log_name}"
        )

    async def async_stop(self):
        """Close the link for good: the entry is unloaded, or Home Assistant stops."""
        self._is_stopping = True
        self.ids.report()  # what the remote's answer was still awaited for: it is not told again
        if self._remove_stop_listener is not None:
            self._remove_stop_listener()
            self._remove_stop_listener = None
        if self._remove_listener is not None:
            self._remove_listener()
            self._remove_listener = None
        if self._remove_registry_listener is not None:
            self._remove_registry_listener()
            self._remove_registry_listener = None
        if self._task is not None:
            self._task.cancel()
            await asyncio.wait([self._task])  # unlike awaiting it, keeps a cancellation of the caller
            self._task = None
        for entity in self._entities:
            self._hass.states.async_remove(entity)
        self._entities = set()
        self._show_repairs([], {})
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
            previous = self.history[-1]["event"] if self.history else None
            self._note(event, reason)
            # Once per outage, at info level (quality scale rule); a warning when the user must act, even
            # in an outage that began otherwise (the remote rebooted, then another one got its address).
            if event == "wrong_instance" and previous != "wrong_instance":
                log = _LOGGER.warning
            elif self._failing:
                log = _LOGGER.debug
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
            info = await async_get_discovery_info(  # a frozen remote raises TimeoutError: see DISCOVERY_TIMEOUT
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
            async with asyncio.timeout(CALL_TIMEOUT):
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
            tasks = [task for task in (init, self._registry_task, self._metadata_task, self._origin_task) if task is not None]
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            was_connected = self._connection is not None
            self._connection = None
            self._subscriptions = {}
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(ConnectionError("the link closed"))
            self._pending = {}
            self._on_answer = {}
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
            # The reload action only reloads a YAML remote whose configuration changed.
            _LOGGER.error("%s refuses the access token: fix it in configuration.yaml, then call "
                          "remote_homeassistant.reload; if the fix was on the remote (same token), reload the "
                          "entry: Settings > Devices & services, ⋮ next to the remote > Reload", self.log_name)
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
                    if self._origins_asked:
                        self._origins_share *= 8  # or another message was: fewer at a time costs little
                    if self._metadata_asked:
                        self._metadata_too_big += 1  # or another message was
                        if self._metadata_too_big == 2:  # the next connections would close on the same answer
                            _LOGGER.warning(
                                "%s: devices and categories are no longer copied until a reload", self.log_name)
                return data.data

            if data.type != aiohttp.WSMsgType.TEXT:
                continue
            # The client asks for no compression: this is what the link carried, headers and TLS aside.
            self.bytes_received["messages"] += len(data.data.encode())

            try:
                message = data.json(loads=loads)
                if _LOGGER.isEnabledFor(logging.DEBUG):  # can be turned on while connected
                    # Type and entity only: states hold locations, codes and other private data.
                    event = message.get("event") or {}
                    if "event_type" in event or message.get("type") != "event":
                        kind, entities = event.get("event_type", ""), (event.get("data") or {}).get("entity_id", "")
                    else:  # subscribe_entities: the first event adds them all, keep it to a count
                        kind = f"states +{len(event.get('a', {}))}"
                        entities = " ".join([*event.get("c", {}), *event.get("r", ())])
                    _LOGGER.debug("received %s %s %s", message.get("type"), kind, describe_error(entities, None))
                    if message.get("success") is False:
                        _LOGGER.debug("refused: %s", describe_error((message.get("error") or {}).get("message", ""), None))
                if message.get("type") == "result":
                    self._metadata_asked.discard(message.get("id"))
                future = self._pending.pop(message.get("id"), None)
                on_answer = self._on_answer.pop(message.get("id"), None)
                if future is not None:
                    if not future.done():
                        try:
                            if on_answer is not None and message.get("success", True):
                                on_answer(message["result"])
                        except Exception as err:  # pylint: disable=broad-except
                            future.set_exception(err)
                        else:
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

    async def call(self, message_type, timeout=None, on_answer=None, unanswered=None, **extra_args) -> dict:
        """Send a command to the remote and return its answer.

        on_answer gets the result of a successful answer from the receive loop, in the order of the messages.
        unanswered holds the id of the command until its answer, even one that comes too late.
        Raises HomeAssistantError at once when the link is down, or when no answer comes in time.
        """
        connection = self._connection
        if connection is None or connection.closed:
            raise HomeAssistantError(f"{self.log_name} is not connected", **self._translated("not_connected"))

        _id = self._next_id()
        future = self._pending[_id] = self._hass.loop.create_future()
        if on_answer is not None:
            self._on_answer[_id] = on_answer
        if unanswered is not None:
            unanswered.add(_id)
        try:
            await connection.send_json({"id": _id, "type": message_type, **extra_args})
            async with asyncio.timeout(timeout or CALL_TIMEOUT):
                return await future
        except (aiohttp.ClientError, ConnectionError) as err:
            raise HomeAssistantError(f"{self.log_name} is not connected: {self._describe(err)}",
                                     **self._translated("no_answer")) from err  # it can have left before the cut
        except TimeoutError as err:
            raise NoAnswer(f"{self.log_name} did not answer", **self._translated("no_answer")) from err
        finally:
            self._pending.pop(_id, None)
            self._on_answer.pop(_id, None)

    async def _subscribe(self, handler, **command):
        """Send a subscription command, handler then gets its events. Returns its id and the remote's answer."""
        _id = self._next_id()
        self._subscriptions[_id] = handler
        future = self._pending[_id] = self._hass.loop.create_future()
        try:
            await self._connection.send_json({"id": _id, **command})
            async with asyncio.timeout(CALL_TIMEOUT):
                message = await future
        finally:
            self._pending.pop(_id, None)
        if not message.get("success", True):
            self._subscriptions.pop(_id, None)
        return _id, message

    @staticmethod
    def _reason(message):
        error = message.get("error") or {}
        return error.get("message") or error.get("code") or "no reason given"  # some errors have no text

    def _error_of(self, message):
        return self._describe(self._reason(message))

    async def subscribe(self, handler, event_type):
        """Have handler called with each event of this type fired on the remote."""
        _id, message = await self._subscribe(handler, type="subscribe_events", event_type=event_type)
        if not message.get("success", True):
            # A token of a non-admin user only gets the events Home Assistant allows to everyone.
            _LOGGER.warning("%s does not send the %s events: %s", self.log_name, event_type, self._error_of(message))

    @callback
    def _lost(self):
        """The link dropped: keep the entities, unavailable with their attributes, until it is back."""
        if not self._is_stopping:  # unloaded: async_stop removes them
            for entity_id in self._entities:
                if (state := self._hass.states.get(entity_id)) is not None:
                    if state.state != STATE_UNAVAILABLE:  # a failed reconnection must not overwrite it
                        self._before_outage[entity_id] = state
                    self._hass.states.async_set(entity_id, STATE_UNAVAILABLE, state.attributes)
        for camera in self.cameras.values():
            camera.async_set_unavailable()
        # A reload or an options save is not a drop, nor a new failure of the same outage: automations watch this state.
        if not self._is_stopping and not self._failing:
            self.set_connection_state(STATE_DISCONNECTED)

    def _not_split_here(self, sources, service):
        """What is left to forward of homeassistant.toggle: Home Assistant calls light.toggle for the lights, groups included.

        That one is forwarded too: both would cancel out.
        """
        left, seen, sources = set(), set(), list(sources)
        while sources:
            source = sources.pop()
            if source in seen:
                continue
            seen.add(source)
            if source in self._groups:
                sources += [member for member in self._groups[source] if isinstance(member, str)]
            elif self.ids.last_id(source) not in self._entities or not self._hass.services.has_service(
                    source.partition(".")[0], service):
                left.add(source)
        return left

    async def _forward_call(self, event):
        """Send a local action to the remote instance.

        The affected entity_id has to originate from that remote instance,
        otherwise the event is discarded.
        """
        if event.origin is not EventOrigin.local:
            return  # an action that ran on a remote, relayed by "Subscribed events": not one to run on another

        event_data = event.data
        service_data = event_data["service_data"]

        if not service_data:
            return

        if event_data["domain"] == "recorder":
            return  # purging the history kept here must not purge the remote's

        entity_ids = service_data.get("entity_id", None)

        if not entity_ids:
            return

        if isinstance(entity_ids, str):
            entity_ids = (entity_ids.lower(),)

        sources = {
            entity_id: source
            for entity_id in self._entities.intersection(entity_ids) if (source := self.ids.source_at(entity_id))
        }
        entity_ids = set(sources.values())
        if event_data["domain"] == "homeassistant" and event_data["service"] in ("turn_on", "turn_off", "toggle"):
            entity_ids = self._not_split_here(entity_ids, event_data["service"])
        if not entity_ids:
            return

        try:
            await async_check_user(self._hass, event.context, event_data["domain"], event_data["service"], sources)
        except Unauthorized:  # Home Assistant fires the event before it checks the user
            _LOGGER.warning("%s.%s was not sent to %s: the user who asked for it is not allowed to run it",
                            event_data["domain"], event_data["service"], self.log_name)
            return

        event_data = copy.deepcopy(event_data)
        event_data["service_data"]["entity_id"] = list(entity_ids)
        for target in LOCAL_TARGETS:
            event_data["service_data"].pop(target, None)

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
                self.log_name, action, targets, self._error_of(message),
            )

    def _relay(self, entity_id, state, attr):
        """Publish a remote state on this instance, unless a filter leaves it out. Changes attr."""
        if self._is_stopping:
            return  # unloaded: the entry's next connection relays it, cameras included
        remote_entity_id = entity_id
        self._all_entity_names.add(entity_id)

        if (
            self._placement_stale
            and not self._is_placed(entity_id)
            and (entity_id not in self.ids or entity_id in self._held)
        ):
            # New on the remote: its registry entry came just before, and a Never filter on its device's label or
            # area must know them before it is relayed or registered here (#424). Without a registry entry it is
            # relayed once the registries are read again, a moment later.
            self._held[entity_id] = (state, attr)
            if entity_id not in self.ids and entity_id not in self._source_ids and self.ids.must_ask(entity_id):
                self._unsure.add(entity_id)  # already: it can be the one another entity took the name of
                self._ask_origins()
            return
        if entity_id in self._answered:
            self._held[entity_id] = (state, attr)  # its entry is still another one's, until _split_replaced
            return
        self._held.pop(entity_id, None)  # placed during the refresh: this newer state wins over the held one

        if self._came_back.get(entity_id) or self._is_own(attr.get("unique_id")):
            return  # this instance's own entity: relayed again, each side would copy the other's copies for ever

        if not self._entity_filter(entity_id, self._placement.get(entity_id, NOWHERE)):
            return

        unsure = self._is_unsure(entity_id, attr)
        if not unsure and entity_id not in self.ids:
            self.ids.attach([entity_id], self._source_ids)
            # New here, or renamed on the remote: only its registry tells
            unsure = (
                entity_id not in self.ids and entity_id not in self._source_ids and self.ids.must_ask(entity_id)
            )
        if unsure:
            self._held[entity_id] = (state, attr)
            self._unsure.add(entity_id)
            self._ask_origins()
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

        automatic_id = self.ids.automatic_id(entity_id)
        domain, object_id = split_entity_id(automatic_id)
        registered = self.ids.entry(entity_id)
        entity_id = automatic_id.lower() if registered is None else self.ids.entity_id(entity_id)

        # A local entity with this ID keeps its state; a camera handles its own ID.
        is_camera = domain == "camera" and self.add_cameras is not None
        if not is_camera and (entity_id is None or registered is None and self._is_local_entity(entity_id)):
            if automatic_id not in self._left_to_local:
                self._left_to_local.add(automatic_id)
                _LOGGER.warning(
                    "%s: %s not relayed, because a local entity has that ID; set an entity prefix",
                    self.log_name, self._describe(automatic_id),
                )
            return
        raw_friendly_name = attr.get("friendly_name")
        orig_name = (
            self._prefixed_entity_friendly_name(raw_friendly_name)
            if raw_friendly_name
            else object_id.replace("_", " ").title()
        )
        if registered is None:
            registered = self.ids.register(remote_entity_id, orig_name, self._source_ids)
            if self._source_ids_asked and remote_entity_id not in self._source_ids:
                self._unsure.add(remote_entity_id)  # the first one with an entry there: not held, asked all the same
                self._ask_origins()
            self._copy_precisions([remote_entity_id])  # known since before it had an entry
            entity_id = registered.entity_id
        # A camera entity writes its own name, after customize: writing the remote's here too would make
        # the two alternate at every state change.
        elif remote_entity_id not in self.cameras and registered.original_name != orig_name:
            registered = er.async_get(self._hass).async_update_entity(registered.entity_id, original_name=orig_name)
        attr["unique_id"] = registered.unique_id
        if not is_camera:
            self._apply_metadata(remote_entity_id, registered)

        # Group members refer to remote IDs; local customizations already use local IDs.
        # Keep unexpected member values as-is: raising here would drop the link.
        custom = self._hass.data[DATA_CUSTOMIZE].get(entity_id) if DATA_CUSTOMIZE in self._hass.data else {}
        self._groups.pop(remote_entity_id, None)
        if domain == "group" and isinstance(attr.get(CONF_ENTITY_ID), list):
            if CONF_ENTITY_ID not in custom:
                self._groups[remote_entity_id] = attr[CONF_ENTITY_ID]
                for member in attr[CONF_ENTITY_ID]:
                    if isinstance(member, str):
                        self._member_of.setdefault(member, set()).add(remote_entity_id)
            attr[CONF_ENTITY_ID] = self._members_here(attr[CONF_ENTITY_ID])

        # Add local customization data
        attr.update(custom)

        for attrId, value in attr.items():
            if attrId == "friendly_name":
                attr[attrId] = self._prefixed_entity_friendly_name(value)
            if attrId == "entity_picture":
                attr[attrId] = self._full_picture_url(value)

        if domain == "camera" and self.add_cameras is not None:
            self._update_camera(remote_entity_id, attr["unique_id"], state, attr)
            return
        if entity_id not in self._entities:
            self._rename_members(self._member_of.get(remote_entity_id, ()), entity_id)
            self._appeared.add(entity_id)
        self._entities.add(entity_id)
        self._written.add(entity_id)
        self._hass.states.async_set(entity_id, state, attr)

    def _members_here(self, members):
        here = []
        for member in members:
            if isinstance(member, str) and valid_entity_id(member):
                if (member := self.ids.last_id(member)) is None:
                    continue  # that ID is another entity's, of another remote maybe: an action on the group would reach it
            here.append(member)
        return here

    def _rename_members(self, groups, missing=None):
        """These groups of the remote were relayed before a member had its ID, or before another entity took it."""
        for group in groups:
            here = self.ids.entity_id(group)
            if (group in self._groups and here in self._entities and (state := self._hass.states.get(here)) is not None
                    and (missing is None or missing not in state.attributes.get(CONF_ENTITY_ID, ()))):
                self._hass.states.async_set(
                    here, state.state, {**state.attributes, CONF_ENTITY_ID: self._members_here(self._groups[group])})

    def _name_in_groups(self):
        """Entities appeared: a group, of another remote maybe, can have given their ID to a member it does not relay."""
        if not self._appeared:
            return
        appeared, self._appeared = self._appeared, set()
        for remote in self.all_remotes():
            remote._rename_members([
                group for group in remote._groups if (state := self._hass.states.get(remote.ids.entity_id(group) or ""))
                and any(isinstance(member, str) and member in appeared for member in state.attributes.get(CONF_ENTITY_ID) or ())
            ])

    def _removed(self, entity_id):
        """The remote removed an entity."""
        self._held.pop(entity_id, None)
        self._answered.discard(entity_id)
        self._groups.pop(entity_id, None)
        self._came_back.pop(entity_id, None)
        self._source_ids.pop(entity_id, None)
        camera = self.cameras.pop(entity_id, None)
        self._all_entity_names.discard(entity_id)  # the remote's own ID, as _relay adds it
        source, entity_id = entity_id, self.ids.entity_id(entity_id)
        self.ids.release(source)
        if camera is not None:
            camera.async_remote_removed()
        elif entity_id in self._entities:  # else not ours: a filter kept it local, the ID may be a local entity's
            self._entities.remove(entity_id)
            self._written.discard(entity_id)  # the ID is free: a local entity may take it now
            self._hass.states.async_remove(entity_id)

    def _fire_event(self, message):
        """An event of the remote: a state when the remote sends every state_changed, else fired here."""
        if message["type"] != "event":
            return
        event = message["event"]
        if self._subscribe_events.isdisjoint((event["event_type"], MATCH_ALL)):
            return  # not asked for: a remote must not fire what it wants here, a call_service for one
        if event["event_type"] == EVENT_STATE_CHANGED:
            data = event["data"]
            if not data["new_state"]:
                self._removed(data["entity_id"])
            else:
                self._relay(data["entity_id"], data["new_state"]["state"], data["new_state"]["attributes"])
                self._name_in_groups()
            return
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

    def _got_states(self, states):
        """All the states the remote sends, at connection or after a filter changed: relay them, drop the others."""
        self._all_entity_names = set()
        listed = {entity["entity_id"] for entity in states}
        passing = {
            entity_id for entity_id in listed if self._entity_filter(entity_id, self._placement.get(entity_id, NOWHERE))
        }
        for gone in self.cameras.keys() - passing:
            # removed on the remote during a drop, or left out since by a label or an area: no more images
            self.cameras.pop(gone).async_remote_removed()
        for gone in self.ids.attached() - passing:
            self.ids.release(gone)
        # The others are asked again if they come back: another entity can have the name, or its decimals change
        self._source_ids = {source: known for source, known in self._source_ids.items() if source in passing}
        self._groups, self._member_of = {}, {}
        self.ids.set_listed(listed)
        if self._placement_stale:  # _relay holds these. They get their entry now all the same: another can need its ID
            self._held.update({
                entity["entity_id"]: (entity["state"], entity["attributes"]) for entity in states
                if not self._is_placed(entity["entity_id"]) and entity["entity_id"] not in self.ids})
        missing = {source_id for source_id, source in self.ids.by_source_id().items() if source is None} if self._answered else ()
        self.ids.attach([  # all at once: one can have the ID of another
            entity["entity_id"] for entity in states
            if entity["entity_id"] in passing and not self._is_unsure(entity["entity_id"], entity["attributes"])
            # Its entry can still be another one's, until _split_replaced
            and (entity["entity_id"] not in self._answered or self._source_ids.get(entity["entity_id"]) in missing)
            and not self._came_back.get(entity["entity_id"]) and not self._is_own(entity["attributes"].get("unique_id"))
        ], self._source_ids)
        known = self._entities
        self._entities = set()
        for entity in sorted(states, key=lambda entity: entity["entity_id"].startswith("group.")):  # after their members
            try:
                self._relay(entity["entity_id"], entity["state"], entity["attributes"])
            except Exception as err:  # pylint: disable=broad-except
                # one entity we cannot relay must not hide the others
                _LOGGER.warning("%s: could not relay an entity: %s", self.log_name, self._describe(err))
        self._name_in_groups()
        # Still listed and let through: a threshold filter that left its current value out keeps its last state,
        # the one from before the outage rather than unavailable.
        kept = (known - self._entities) & {self.ids.entity_id(entity_id) for entity_id in passing}
        # A local entity took the ID during the drop: its state is neither restored nor removed.
        local = {entity_id for entity_id in known - self._entities if self._is_local_entity(entity_id)}
        kept -= local
        known -= local
        for entity_id in kept:
            if (state := self._before_outage.get(entity_id)) is not None:
                self._hass.states.async_set(entity_id, state.state, state.attributes)
        self._entities |= kept
        self._before_outage = {}
        for entity_id in known - self._entities:
            # kept as unavailable during the outage, gone from the remote (or filtered out) since
            self._written.discard(entity_id)
            self._hass.states.async_remove(entity_id)
        if not self._source_ids_asked:
            self._source_ids_asked = True
            self._unsure |= self.ids.to_ask()
        self._list_received = True
        if self._unsure:
            self._ask_origins()  # and then:
        elif self._states_subscribed and (self._origin_task is None or self._origin_task.done()):  # else done after it
            self._list_attached()

    def _list_attached(self):
        """Every entity of the list has its entry: settle what depended on that, here and for the other remotes."""
        self.ids.mark_gone(self._held)
        if self.registry_metadata.enabled:
            self.registry_metadata.restore_deselected()  # those renamed on the remote out of the selection
        remotes = self.all_remotes()
        if any([remote.settle_ids() for remote in remotes]):  # all of them, not up to the first one
            for remote in remotes:  # the others too: one that changed its ID wrote to theirs until now
                if remote is self or remote._connection is not None and remote._states_subscribed:
                    remote.relay_again()
        settled = self.ids.settled()
        for remote in remotes - {self}:  # one that is down wrote there too: not to remove when it is back, or unloaded
            for entity_id in remote._entities & settled - self._entities:  # nothing to show there, a filter says
                self._hass.states.async_remove(entity_id)
            remote._entities -= settled
            remote._written -= settled

    @callback
    def settle_ids(self):
        """A remote is up: an ID two of them wrote to can be settled. True when an entity changed its ID."""
        changed = self._connection is not None and self._states_subscribed and self.ids.decide()
        self.ids.report()
        return changed

    @callback
    def relay_again(self):
        self._entry.async_create_background_task(
            self._hass, self._relay_again(), f"{DOMAIN} new entity IDs of {self.log_name}"
        )

    async def _relay_again(self):
        """Relay every state of the remote again, after some entities changed their entry."""
        try:
            if self._entities_subscription is None:
                await self._read_states(on_answer=self._got_states)
            else:
                self._got_states(self._known_states())
        except _LINK_ERRORS as err:  # the next connection does it
            _LOGGER.debug("%s: could not read the states: %s", self.log_name, self._describe(err))

    def _known_states(self):
        return [
            {"entity_id": entity_id, "state": state, "attributes": dict(attributes)}
            for entity_id, (state, attributes) in self._remote_states.items()
        ]

    def _entities_changed(self, event, first):
        """An event of subscribe_entities: {"a": added, "c": changed, "r": removed}, states in short keys.

        The first one holds every state that passes the filter. A change only holds what changed: the
        remote's states are kept here to apply it to.
        """
        if first:
            self._remote_states = {
                entity_id: (short.get("s"), short.get("a") or {}) for entity_id, short in event.get("a", {}).items()
            }
            self._got_states(self._known_states())
            return
        for entity_id, short in event.get("a", {}).items():
            self._remote_states[entity_id] = (short.get("s"), short.get("a") or {})
        for entity_id, diff in event.get("c", {}).items():
            if (known := self._remote_states.get(entity_id)) is None:
                continue
            added, removed = diff.get("+", {}), diff.get("-", {}).get("a", ())
            attributes = {key: value for key, value in known[1].items() if key not in removed}
            attributes.update(added.get("a", {}))
            self._remote_states[entity_id] = (added.get("s", known[0]), attributes)
        for entity_id in (*event.get("a", {}), *event.get("c", {})):
            if (known := self._remote_states.get(entity_id)) is not None:
                try:
                    self._relay(entity_id, known[0], dict(known[1]))
                except Exception as err:  # pylint: disable=broad-except
                    _LOGGER.warning("%s: could not relay an entity: %s", self.log_name, self._describe(err))
        self._name_in_groups()
        for entity_id in event.get("r", ()):
            self._remote_states.pop(entity_id, None)
            self._removed(entity_id)

    async def _subscribe_entities(self):
        """Have the remote send only the states that pass the filter, then only what changes in them.

        Home Assistant 2024.9 or later; False when the remote refuses: it then sends every state_changed,
        filtered here.
        """
        first = True

        def handler(message):  # its result went to _subscribe: only events come here
            nonlocal first
            was_first, first = first, False
            self._entities_changed(message["event"], was_first)

        _id, message = await self._subscribe(
            handler, type="subscribe_entities", **self._entity_filter.remote_filter(self._placement)
        )
        if not message.get("success", True):
            _LOGGER.debug("%s does not filter the states it sends: %s", self.log_name, self._error_of(message))
            return False
        self._entities_subscription = _id
        return True

    async def _read_states(self, on_answer=None):
        """Every state of the remote, filtered here: the way of a remote before 2024.9, and the options form's.

        on_answer gets them in the order of the messages: the state_changed events after the list must win.
        """
        states = await self.call("get_states", timeout=LIST_TIMEOUT, on_answer=on_answer)
        if not states.get("success", True):
            raise HomeAssistantError(f"get_states refused: {self._error_of(states)}")
        return states["result"]

    async def _read_placement(self):
        """What the registries of the remote tell of its entities, for the filters that use it."""
        entities = await self.call("config/entity_registry/list_for_display", timeout=LIST_TIMEOUT)
        sides = (self._entity_filter.include, self._entity_filter.exclude)
        uses_labels = any(rules.labels for rules in sides)
        devices = {"result": []}  # they only tell labels and areas
        if uses_labels or any(rules.areas for rules in sides):
            devices = await self.call("config/device_registry/list", timeout=LIST_TIMEOUT)
        if not (entities.get("success", True) and devices.get("success", True)):
            self._registry_missing(
                "labels, areas and integrations", "label, area, integration and hidden", "2024.4" if uses_labels else "2023.3")
            return {}
        if uses_labels and not (await self.call("config/label_registry/list", timeout=LIST_TIMEOUT)).get("success", True):
            self._registry_missing("labels", "label", "2024.4")  # 2023.3 to 2024.3: the registries answer, without labels
        return placement(entities["result"]["entities"], devices["result"])

    def _registry_missing(self, what, filters, version):
        """Once per entry: it is read again at each connection and at each registry change."""
        log = _LOGGER.debug if self._registry_warned else _LOGGER.warning
        self._registry_warned = True
        log("%s does not tell the %s of its entities (it needs Home Assistant %s or later): the %s filters "
            "match nothing", self.log_name, what, version, filters)

    def _registry_changed(self, message):
        """An entity, label, area or device changed on the remote: read again what is used of its registries."""
        if message["type"] == "event":
            data = message["event"].get("data") or {}
            entity_id = data.get("entity_id", "")
            if "options" in (data.get("changes") or {}) and _is_sensor(entity_id) and entity_id in self.ids and self._states_subscribed:
                self._unsure.add(entity_id)  # its decimals, maybe
                self._ask_origins()
            names = {entity_id, data.get("old_entity_id", entity_id)}
            if entity_id and (data.get("action") != "update" or len(names) > 1):  # another entity's from now on
                for name in names:
                    self._source_ids.pop(name, None)
                    self._came_back.pop(name, None)
                if self._entity_filter.uses_registry:
                    self._moved |= names
            if self._entity_filter.uses_registry:
                self._registry_changes = self._placement_stale = True
                self._start_refresh()
            if self.registry_metadata.enabled:
                self._metadata_changes = True
                if self._metadata_task is None or self._metadata_task.done():
                    self._metadata_task = self._entry.async_create_background_task(
                        self._hass, self._refresh_metadata(), f"{DOMAIN} metadata of {self.log_name}"
                    )

    def _apply_metadata(self, source_id, registered):
        try:
            self.registry_metadata.apply(source_id, registered)
        except Exception:  # optional metadata errors must not discard the incoming state
            _LOGGER.debug("%s: could not update optional registry metadata", self.log_name)

    async def _refresh_metadata(self, subscribe=False):
        """Optional background work: a refused or silent registry never costs the link."""
        try:
            if subscribe and not self._entity_filter.uses_registry:
                await self.subscribe(self._registry_changed, "device_registry_updated")
        except _LINK_ERRORS:
            return  # read again on a registry change or the next connection
        while self._metadata_changes and self._metadata_too_big < 2:
            await asyncio.sleep(REGISTRY_DELAY)
            self._metadata_changes = False  # those of the wait are in what is read now
            try:
                # Limit optional work independently of the large state-list timeout.
                results = await asyncio.gather(
                    self.call("config/entity_registry/list_for_display", METADATA_TIMEOUT, unanswered=self._metadata_asked),
                    self.call("config/device_registry/list", METADATA_TIMEOUT, unanswered=self._metadata_asked),
                    return_exceptions=True,
                )
                entities, devices = (
                    reply.get("result") if isinstance(reply, dict) and reply.get("success", True) else None
                    for reply in results
                )
                self.registry_metadata.snapshot(
                    entities, {row["id"]: row for row in devices} if devices is not None else None
                )
                if entities is not None and devices is not None:
                    self._metadata_too_big = 0
                if self._is_stopping:
                    return
                for source_id in self.registry_metadata.selected:
                    if self.ids.entity_id(source_id) in self._entities:  # else excluded, local, or a camera-platform entity
                        self._apply_metadata(source_id, self.ids.entry(source_id))
                self.registry_metadata.restore_deselected()  # those renamed on the remote out of the selection
            except Exception:  # metadata is optional; a change that came in meanwhile is still read
                _LOGGER.debug("%s: could not apply optional registry metadata", self.log_name, exc_info=False)

    def _start_refresh(self):
        if self._registry_changes and self._states_subscribed and (
            self._registry_task is None or self._registry_task.done()
        ):
            self._registry_task = self._entry.async_create_background_task(
                self._hass, self._refresh_placement(), f"{DOMAIN} registry of {self.log_name}"
            )

    async def _refresh_placement(self):
        turns = {}  # held entity -> how many reads it waited for
        while self._registry_changes:  # a change during a refresh may come after the remote read its registry
            await asyncio.sleep(REGISTRY_DELAY)  # changes come in bursts: read once after
            self._registry_changes = False
            # Their registry entry came before their state: this answer has it, if there is one
            waiting = dict.fromkeys(self._held, NOWHERE)
            turns = {entity_id: turns.get(entity_id, 0) + 1 for entity_id in self._held}
            late = {entity_id for entity_id, count in turns.items() if count >= PLACEMENT_TURNS}
            try:
                placement_now = waiting | await self._read_placement()
                self._moved = self._moved - late if self._registry_changes else set()
                changed = self._entity_filter.placed(placement_now) != self._entity_filter.placed(self._placement)
                self._placement = placement_now
                if changed and self._entities_subscription is None:
                    await self._read_states(on_answer=self._got_states)
                elif changed:
                    old, self._entities_subscription = self._entities_subscription, None
                    self._subscriptions.pop(old, None)
                    await self.call("unsubscribe_events", subscription=old)
                    # Its first event relays what the labels or areas now include, and drops what they leave out.
                    if not await self._subscribe_entities():
                        raise HomeAssistantError("the remote no longer filters the states it sends")
            except (HomeAssistantError, TimeoutError, aiohttp.ClientError, ConnectionError) as err:
                # Filtered on the old labels until the link is back: the next connection reads them again.
                _LOGGER.debug("%s: could not apply the new labels and areas: %s", self.log_name, self._describe(err))
                if self._connection is not None:
                    await self._connection.close()
                return
            if not self._registry_changes:
                self._placement_stale = False
                self._release_held()
            elif late:  # it never stops changing: with what is known, rather than never
                self._release_held(late)

    def _is_placed(self, entity_id):
        """Whether the registries, as last read, tell of this entity, not of one that had its name before."""
        return entity_id in self._placement and entity_id not in self._moved

    def _is_own(self, unique_id):
        """Whether a remote gave this unique ID to an entity it relays from this instance."""
        return isinstance(unique_id, str) and unique_id.startswith(self._own_unique_ids)

    def _is_unsure(self, entity_id, attr):
        """Whether only the remote's registry tells if it relays this entity from here.

        Relayed states carry their unique ID in every 4.x, except cameras since 4.7 and what the remote restores
        at its start.
        """
        return (
            "unique_id" not in attr
            and (attr.get("restored") or entity_id.startswith("camera."))
            and entity_id not in self._came_back
            and entity_id not in self.ids
        )

    def _ask_origins(self):
        if self._origin_task is None or self._origin_task.done():
            self._origin_task = self._entry.async_create_background_task(
                self._hass, self._read_origins(), f"{DOMAIN} origins of {self.log_name}"
            )

    async def _read_origins(self):
        """Ask the remote's registry what the states do not tell, and relay the entities held for it.

        Which ones it relays from this instance, and which one each is, even renamed.
        """
        await asyncio.sleep(0)  # the first states come as one list: ask once for all of them
        while self._unsure:
            asked = sorted(self._unsure, key=lambda entity_id: (entity_id not in self._held, entity_id))[:self._origins_per_call or None]
            self._unsure.difference_update(asked)
            try:
                # Applied in the order of the messages: the entity can be replaced right after
                answered = await self._get_entries(asked, lambda entries, asked=asked: self._got_origins(asked, entries))
                if not answered:  # refused by an old Home Assistant, or no answer: all relayed, as before
                    asked, self._unsure = {*asked, *self._unsure}, set()
                    self._got_origins(asked, None)
                if self._replaced and not self._unsure:  # a later answer can tell that another one was renamed too
                    await self._split_replaced()
            except HomeAssistantError:
                return  # the link is down: the next connection asks again
        left, self._answered = self._answered, set()
        self._release_held(left)  # those a filter left out for a moment
        self._list_attached()

    @property
    def _origins_per_call(self):
        """An answer over the size limit closes the link. 0: even one entry was too large, ask no more."""
        most = min(ORIGINS_PER_CALL, max(1, (self._max_msg_size or DEFAULT_MAX_MSG_SIZE) // 4096))
        return max(1, most // self._origins_share) if self._origins_share < most * 8 else 0

    async def _get_entries(self, entity_ids, on_answer):
        """The remote's registry entries of these entities. False when it does not answer."""
        if not self._origins_per_call:
            return False
        self._origins_asked = True
        try:
            message = await self.call("config/entity_registry/get_entries", timeout=LIST_TIMEOUT,
                                      entity_ids=entity_ids, on_answer=on_answer)
        except NoAnswer:
            return False
        finally:
            self._origins_asked = False
        return message.get("success", True)

    def _got_origins(self, asked, entries):
        known, before = self.ids.by_source_id(), self.ids.source_ids()
        for entity_id in asked:
            found = (entries or {}).get(entity_id) or {}
            source_id = self._source_ids[entity_id] = NO_ANSWER if entries is None else found.get("id")
            if entity_id in self._held:
                self._came_back[entity_id] = self._is_own(found.get("unique_id"))
                self._answered.add(entity_id)
            other = known.get(source_id, entity_id)
            if other not in (None, entity_id):
                self._replaced.add(other)
            if entries is not None and entity_id not in self._held and (
                    other not in (None, entity_id) or before.get(entity_id) not in (None, source_id)):
                self._replaced.add(entity_id)  # another one has this name now: the one before can have a new name
            elif entries is not None:
                self.ids.set_source_id(entity_id, source_id)
        more = self._unsure & self._held.keys()
        ready = [
            entity_id for entity_id in self._answered & self._held.keys()
            if known.get(source_id := self._source_ids.get(entity_id)) in (None, entity_id)
            # Another one had this name: where is it now? A later answer can tell, and that one has the entry
            and not (more and before.get(entity_id) not in (None, source_id))
        ]
        self._answered.difference_update(ready)
        self.ids.attach([
            entity_id for entity_id in ready if not self._came_back.get(entity_id)
            # Maybe left out by a filter, once placed: _relay tells. By its name alone, it could take the entry of another
            and (self._source_ids.get(entity_id) in known or not self._placement_stale or self._is_placed(entity_id)
                 and self._entity_filter(entity_id, self._placement[entity_id]))
        ], self._source_ids)
        self._release_held(ready)
        self._note_precisions(entries or {})
        self._copy_precisions()

    def _note_precisions(self, entries):
        for entity_id, entry in entries.items():
            if entry and _is_sensor(entity_id):
                options = (entry.get("options") or {}).get("sensor") or {}
                chosen = options.get("display_precision")
                self._precisions[entity_id] = options.get(SUGGESTED_PRECISION) if chosen is None else chosen

    def _copy_precisions(self, sources=None):
        """Show as many decimals as the remote (#231). What the user chooses here is another option, which wins."""
        for entity_id in [*self._precisions] if sources is None else self._precisions.keys() & sources:
            if (entry := self.ids.entry(entity_id)) is None:
                continue  # still held
            precision, options = self._precisions.pop(entity_id), dict(entry.options.get("sensor") or {})
            if options.pop(SUGGESTED_PRECISION, None) != precision:
                if precision is not None:
                    options[SUGGESTED_PRECISION] = precision
                er.async_get(self._hass).async_update_entity_options(entry.entity_id, "sensor", options or None)

    async def _split_replaced(self):
        """An entity was renamed on the remote, and another one now has its name: each gets its own entry."""
        others, self._replaced, before = sorted(self._replaced), set(), self.ids.source_ids()
        known = self.ids.by_source_id()

        def got(entries, asked):
            for entity_id in asked:
                self._source_ids[entity_id] = (entries.get(entity_id) or {}).get("id")
            self._note_precisions(entries)

        done, seen = 0, set(others)
        while asked := others[done:done + (self._origins_per_call or len(others))]:
            done += len(asked)
            if not await self._get_entries(asked, lambda entries, asked=asked: got(entries, asked)):
                for entity_id in asked:  # at least, it is not the one it was
                    if self._source_ids.get(entity_id, before.get(entity_id)) == before.get(entity_id):
                        self._source_ids[entity_id] = NO_ANSWER
            for entity_id in asked:  # it can be a known one too, renamed: who has the name of that one now?
                if (other := known.get(self._source_ids.get(entity_id))) is not None and other not in seen:
                    seen.add(other)
                    others.append(other)
        self._answered = set()
        for entity_id in others:
            if (camera := self.cameras.pop(entity_id, None)) is not None and camera.hass is not None:
                await camera.async_remove()
            self.ids.release(entity_id)
        await self._relay_again()
        self._copy_precisions()

    def _release_held(self, entity_ids=None):
        """Relay the entities (all by default) that waited for an answer of the remote's registries."""
        entity_ids = self._held.keys() & (self._held.keys() if entity_ids is None else entity_ids)
        if self._placement_stale:  # some also wait for that answer
            entity_ids = set(filter(self._is_placed, entity_ids))
        held = {entity_id: self._held.pop(entity_id) for entity_id in entity_ids}
        self.ids.attach([  # those already asked about, all at once: _relay does it one by one
            entity_id for entity_id, (_, attr) in held.items()
            if entity_id in self._source_ids and entity_id not in self._answered and not self._came_back.get(entity_id)
            and not self._is_unsure(entity_id, attr) and not self._is_own(attr.get("unique_id"))
            and self._entity_filter(entity_id, self._placement.get(entity_id, NOWHERE))
        ], self._source_ids)
        for entity_id, (state, attr) in held.items():
            if self._entities_subscription is not None:
                # The remote's latest state; none if its new filter leaves the entity out
                if (known := self._remote_states.get(entity_id)) is None:
                    continue
                state, attr = known[0], dict(known[1])
            try:
                self._relay(entity_id, state, attr)
            except Exception as err:  # pylint: disable=broad-except
                _LOGGER.warning("%s: could not relay an entity: %s", self.log_name, self._describe(err))
        self._name_in_groups()

    def _repairs_changed(self, message):
        """A repair appeared, changed or went away on the remote: read the list again (its result went to _subscribe)."""
        self._repairs_changes = True
        if self._repairs_task is None or self._repairs_task.done():
            self._repairs_task = self._entry.async_create_background_task(
                self._hass, self._refresh_repairs(), f"{DOMAIN} repairs of {self.log_name}"
            )

    async def _refresh_repairs(self):
        while self._repairs_changes:  # a change during a read may come after the remote listed them
            self._repairs_changes = False
            try:
                await self._read_repairs()
            except _LINK_ERRORS as err:  # read again at the next connection
                _LOGGER.debug("%s: could not read its repairs: %s", self.log_name, self._describe(err))
                return

    async def _read_repairs(self):
        message = await self.call("repairs/list_issues")
        if not message.get("success"):
            return
        # Not the ones it shows from its own remotes: two instances linked both ways would copy them back forever.
        issues = [i for i in message["result"]["issues"] if not i.get("ignored") and i["domain"] != DOMAIN]
        texts = {}
        if issues:  # the remote's own texts: its integrations may not be installed here
            reply = await self.call(
                "frontend/get_translations", language=self._hass.config.language, category="issues",
                integration=sorted({issue["domain"] for issue in issues}),
            )
            texts = (reply.get("result") or {}).get("resources", {}) if reply.get("success") else {}
        self._show_repairs(issues, texts)

    @callback
    def _show_repairs(self, issues, texts):
        """Show the remote's repairs here; one the remote can fix runs there, after a confirmation here."""
        shown = set()
        if len(issues) > MAX_REPAIRS:
            _LOGGER.warning("%s has %s repairs, only the first %s are shown", self.log_name, len(issues), MAX_REPAIRS)
        for issue in issues[:MAX_REPAIRS]:
            # Under the domain that raised it, as the frontend reads them; issue_domain only gives the icon.
            key = f"component.{issue['domain']}.issues.{issue['translation_key']}"
            placeholders = {
                name: str(value)[:MAX_PLACEHOLDER]
                for name, value in (issue.get("translation_placeholders") or {}).items()
            }
            # A fixable repair often has its text only in a step of its fix flow, named as its author chose.
            steps = sorted(k for k in texts if k.startswith(f"{key}.fix_flow.step.") and k.endswith(".description"))

            def text(full_key, placeholders=placeholders):
                # In one pass, and short: placeholders that hold others could fill the memory from a small message.
                return re.sub(
                    r"\{([^{}]+)\}",
                    lambda found: placeholders.get(found[1], found[0]),
                    str(texts.get(full_key) or "")[:MAX_REPAIR_TEXT],
                )[:MAX_REPAIR_TEXT]

            try:
                severity = ir.IssueSeverity(issue.get("severity"))
            except ValueError:
                severity = ir.IssueSeverity.WARNING
            issue_id = f"{self._entry.entry_id}_{issue['domain']}_{issue['issue_id']}"
            shown.add(issue_id)
            fixable = bool(issue.get("is_fixable"))
            ir.async_create_issue(
                self._hass, DOMAIN, issue_id,
                is_fixable=fixable,
                data={"entry_id": self._entry.entry_id, "domain": issue["domain"], "issue_id": issue["issue_id"]}
                if fixable else None,
                learn_more_url=issue.get("learn_more_url"),
                severity=severity,
                translation_key="remote_fixable_issue" if fixable else "remote_issue",  # hassfest: a description or a fix flow
                translation_placeholders={
                    "remote": self._entry.title,
                    "title": text(f"{key}.title") or issue["issue_id"],
                    "description": text(f"{key}.description") or (text(steps[0]) if steps else ""),
                    "url": self._full_picture_url("/config/repairs"),  # the remote's address, as this instance reaches it
                },
            )
        for issue_id in self._repairs - shown:
            ir.async_delete_issue(self._hass, DOMAIN, issue_id)
        self._repairs = shown

    async def _init(self):
        self._entities_subscription = None
        self._states_subscribed = self._list_received = self._registry_changes = self._placement_stale = False
        self._metadata_asked, self._moved = set(), set()
        self._held, self._unsure, self._came_back = {}, set(), {}  # read again with every state below
        self._source_ids, self._source_ids_asked, self._replaced, self._answered = {}, False, set(), set()
        self._precisions = {}
        self._own_unique_ids = f"{(await async_get_instance_id(self._hass))[:16]}_"
        bug = None
        try:
            try:
                # Before the states: if it fails, the entities stay unavailable instead of coming back for a moment.
                await self.proxy_services.load()
            except _LINK_ERRORS:
                raise
            except Exception as err:  # pylint: disable=broad-except
                bug = err  # ours, not the remote's: the states still come
            for event in self._subscribe_events - {EVENT_STATE_CHANGED}:
                await self.subscribe(self._fire_event, event)
            if self._entity_filter.uses_registry:
                for event in ("entity_registry_updated", "device_registry_updated"):
                    await self.subscribe(self._registry_changed, event)
                self._placement = await self._read_placement()
            if not await self._subscribe_entities():
                await self.subscribe(self._fire_event, EVENT_STATE_CHANGED)
                await self._read_states(on_answer=self._got_states)
            self._states_subscribed = True
            if self._list_received and (self._origin_task is None or self._origin_task.done()):
                self._list_attached()
            self._start_refresh()  # labels changed since they were read above
            if self.registry_metadata.enabled:
                self._metadata_changes = True
                if self._metadata_task is None or self._metadata_task.done():
                    self._metadata_task = self._entry.async_create_background_task(
                        self._hass, self._refresh_metadata(subscribe=True), f"{DOMAIN} metadata of {self.log_name}"
                    )
            if not self._entity_filter.uses_registry:  # after the task above: an event would start it without the devices
                await self.subscribe(self._registry_changed, "entity_registry_updated")
            if self._entry.options.get(CONF_RELAY_REPAIRS, True):
                _id, message = await self._subscribe(self._repairs_changed, type="subscribe_events", event_type=REPAIRS_EVENT)
                if message.get("success", True):  # before 2022.8 the remote has no repairs
                    await self._read_repairs()
        except _LINK_ERRORS as err:
            # Connected without its states is worse than a retry: close, the loop reconnects, the outage goes on.
            _LOGGER.debug("%s: could not read the states: %s", self.log_name, self._describe(err))
            if self._connection is not None:
                await self._connection.close()
            return
        except Exception as err:  # pylint: disable=broad-except
            bug = err  # a bug here must not cost the link: what was read so far keeps being relayed
        if bug is not None:
            self._note("error", bug)
            (_LOGGER.debug if self._failing else _LOGGER.error)(
                "%s: unexpected error while reading the states and actions: %s%s",
                self.log_name, self._describe(bug), _frames(bug),
            )
            if not self._states_subscribed:  # nothing comes: a retry, not a link that looks connected
                if self._connection is not None:
                    await self._connection.close()
                return
        # Up only now: a remote that fails here at each attempt is one outage, logged once.
        _LOGGER.info("connected to %s", self.log_name)
        self._failing = self._unsent_logged = False
        self.set_connection_state(STATE_CONNECTED)
