"""What is asked of a remote without a link to it: its discovery page, and the choices of the setup form."""

import asyncio
import json
import logging

import aiohttp
from homeassistant import exceptions
from homeassistant.const import CONF_ACCESS_TOKEN, CONF_HOST, CONF_PORT, CONF_VERIFY_SSL
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util.json import json_loads

from .const import CONF_MAX_MSG_SIZE, CONF_SECURE

_LOGGER = logging.getLogger(__name__)

API_URL = "{proto}://{host}:{port}/api/remote_homeassistant/discovery"
# A frozen remote (TCP accepted, no answer) would hold the link, the setup form or a YAML reload for aiohttp's 5 minutes.
DISCOVERY_TIMEOUT = 30


class ApiProblem(exceptions.HomeAssistantError):
    """Error to indicate problem reaching API."""


class CannotConnect(exceptions.HomeAssistantError):
    """Error to indicate we cannot connect."""


class InvalidAuth(exceptions.HomeAssistantError):
    """Error to indicate there is invalid auth."""


class BadResponse(exceptions.HomeAssistantError):
    """Error to indicate a bad response was received."""


class UnsupportedVersion(exceptions.HomeAssistantError):
    """Error to indicate an unsupported version of Home Assistant."""


class EndpointMissing(exceptions.HomeAssistantError):
    """Error to indicate there is invalid auth."""


def loads(text):
    """Read JSON of the remote, keeping only what Home Assistant can write back to its own files."""
    try:
        return json_loads(text)
    except ValueError:
        # Half of a surrogate pair in a name would block every save of the entity registry: it becomes "?".
        # NaN, which Home Assistant sent before 2022, becomes null, as it sends it now.
        text = json.dumps(json.loads(text, parse_constant=lambda _: None), ensure_ascii=False)
        return json_loads(text.encode("utf-8", "replace"))


async def async_get_discovery_info(hass, host, port, secure, access_token, verify_ssl):
    """Get discovery information from server."""
    url = API_URL.format(
        proto="https" if secure else "http",
        host=host,
        port=port,
    )
    headers = {
        "Authorization": "Bearer " + access_token,
        "Content-Type": "application/json",
    }
    session = async_get_clientsession(hass, verify_ssl)

    # Fetch discovery info location for name and unique UUID
    async with asyncio.timeout(DISCOVERY_TIMEOUT), session.get(url, headers=headers) as resp:
        if resp.status == 404:
            raise EndpointMissing(f"HTTP {resp.status}")
        if 400 <= resp.status < 500:
            raise InvalidAuth(f"HTTP {resp.status}")
        if resp.status != 200:
            raise ApiProblem(f"HTTP {resp.status}")
        info = await resp.json(loads=loads)
        if not isinstance(info, dict):
            raise BadResponse(f"Bad response data: {info}")
        if "uuid" not in info:
            raise UnsupportedVersion()
        return info


async def async_ask(hass, conf, commands):
    """Ask the remote websocket commands on a connection of their own: {command: its answer}.

    It only fills the choices of a form: a command without an answer is left out, nothing is raised.
    """
    answers = {}
    url = f"{'wss' if conf.get(CONF_SECURE) else 'ws'}://{conf[CONF_HOST]}:{conf[CONF_PORT]}/api/websocket"
    session = async_get_clientsession(hass, conf.get(CONF_VERIFY_SSL, True))
    try:
        async with (
            asyncio.timeout(DISCOVERY_TIMEOUT),
            session.ws_connect(url, max_msg_size=conf[CONF_MAX_MSG_SIZE]) as connection,
        ):
            await connection.receive_json()  # auth_required
            await connection.send_json({"type": "auth", "access_token": conf[CONF_ACCESS_TOKEN]})
            await connection.receive_json()  # auth_ok, else the connection closes
            for number, command in enumerate(commands, 1):
                await connection.send_json({"id": number, "type": command})
                answers[command] = await connection.receive_json(loads=loads)
    except (aiohttp.ClientError, OSError, TypeError, ValueError) as err:  # TypeError: closed instead of answering
        _LOGGER.debug("the setup form offers no choice for %s: %s",
                      ", ".join(command for command in commands if command not in answers), type(err).__name__)
    return answers
