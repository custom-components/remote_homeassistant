"""Support for proxy services."""
from __future__ import annotations
import logging
import voluptuous as vol
from homeassistant.core import valid_entity_id
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.service import SERVICE_DESCRIPTION_CACHE

from .const import CONF_SERVICE_PREFIX, CONF_SERVICES, LIST_TIMEOUT, SERVICE_CALL_LIMIT

_LOGGER = logging.getLogger(__name__)


class ProxyServices:
    """Manages remote proxy services."""

    def __init__(self, hass, entry, remote):
        """Initialize a new ProxyServices instance."""
        self.hass = hass
        self.entry = entry
        self.remote = remote
        self.remote_services = {}
        self.registered_services = []

    @property
    def services(self):
        """Return list of service names."""
        result = []
        for domain, services in self.remote_services.items():
            for service in services.keys():
                result.append(f"{domain}.{service}")
        return sorted(result)

    async def load(self):
        """Call to make initial registration of services."""
        message = await self.remote.call("get_services", timeout=LIST_TIMEOUT)
        if not message.get("success", True):
            # Only the proxy actions need the list: the states still come, a retry would refuse again.
            _LOGGER.warning("%s does not list its actions, proxy actions are not available: %s",
                            self.remote.log_name, self.remote._error_of(message))
            return
        self._async_got_services(message)

    async def unload(self):
        """Call to unregister all registered services."""
        description_cache = self.hass.data.get(SERVICE_DESCRIPTION_CACHE, {})

        for domain, service_name in self.registered_services:
            self.hass.services.async_remove(domain, service_name)

            # Remove from internal description cache
            service = f"{domain}.{service_name}"
            if service in description_cache:
                del description_cache[service]

    def _async_got_services(self, message):
        """Called when list of remote services is available."""
        self.remote_services = message["result"]

        # A service prefix is needed to not clash with original service names
        service_prefix = self.entry.options.get(CONF_SERVICE_PREFIX)
        if not service_prefix:
            return

        # Created by Home Assistant once something asks for service descriptions (#190)
        description_cache = self.hass.data.setdefault(SERVICE_DESCRIPTION_CACHE, {})
        for service in self.entry.options.get(CONF_SERVICES, []):
            if not valid_entity_id(service):  # free text in the options form; same format as an entity ID
                _LOGGER.warning("%s: ignoring the service %r, expected domain.service", self.remote.log_name, service)
                continue
            domain, service_name = service.split(".")
            service = service_prefix + service_name

            # Register new service with same name as original service but with prefix
            self.hass.services.async_register(
                domain,
                service,
                self._async_handle_service_call,
                vol.Schema({}, extra=vol.ALLOW_EXTRA),
            )

            # <HERE_BE_DRAGON>
            # Service metadata can only be provided via a services.yaml file for a
            # particular component, something not possible here. A cache is used
            # internally for loaded service descriptions and that's abused here. If
            # the internal representation of the cache change, this sill break.
            # </HERE_BE_DRAGONS>
            service_info = self.remote_services.get(domain, {}).get(service_name)
            if service_info:
                description_cache[f"{domain}.{service}"] = service_info

            if (domain, service) not in self.registered_services:  # registered again at each reconnection
                self.registered_services.append((domain, service))

    async def _async_handle_service_call(self, event) -> None:
        """Handle service call to proxy service."""
        # Raised here, the remote's refusal reaches the frontend and the automation that called.
        service_prefix = self.entry.options.get(CONF_SERVICE_PREFIX)
        message = await self.remote.call(
            "call_service",
            timeout=SERVICE_CALL_LIMIT,
            domain=event.domain,
            service=event.service[len(service_prefix):],
            service_data=event.data.copy(),
        )
        if not message.get("success", True):
            raise HomeAssistantError((message.get("error") or {}).get("message") or "refused by the remote")
