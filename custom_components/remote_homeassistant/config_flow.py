"""Config flow for Remote Home-Assistant integration."""
from __future__ import annotations
import logging
import traceback
from typing import Any, Mapping

from urllib.parse import urlparse

import aiohttp

import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from homeassistant import config_entries, core
from homeassistant.const import (
    CONF_ABOVE,
    CONF_ACCESS_TOKEN,
    CONF_BELOW,
    CONF_ENTITY_ID,
    CONF_HOST,
    CONF_PORT,
    CONF_UNIT_OF_MEASUREMENT,
    CONF_VERIFY_SSL,
    CONF_TYPE,
)
from homeassistant.core import callback, valid_entity_id
from homeassistant.data_entry_flow import section
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.instance_id import async_get
from homeassistant.helpers.selector import (NumberSelector, NumberSelectorConfig, NumberSelectorMode,
                                            SelectOptionDict, SelectSelector, SelectSelectorConfig,
                                            SelectSelectorMode)
from homeassistant.util import slugify

from . import async_yaml_to_config_entry, describe_error, yaml_applies
from .const import (
    CONF_CAMERA_INTERVAL,
    CONF_ENTITY_PREFIX,  # pylint:disable=unused-import
    CONF_ENTITY_FRIENDLY_NAME_PREFIX,
    CONF_EXCLUDE_AREAS,
    CONF_EXCLUDE_DOMAINS,
    CONF_EXCLUDE_ENTITIES,
    CONF_EXCLUDE_HIDDEN,
    CONF_EXCLUDE_INTEGRATIONS,
    CONF_EXCLUDE_LABELS,
    CONF_FILTER,
    CONF_INCLUDE_AREAS,
    CONF_INCLUDE_DOMAINS,
    CONF_INCLUDE_ENTITIES,
    CONF_INCLUDE_INTEGRATIONS,
    CONF_INCLUDE_LABELS,
    CONF_LOAD_COMPONENTS,
    CONF_MAIN,
    CONF_OPTIONS,
    CONF_RELAY_REPAIRS,
    CONF_REMOTE,
    CONF_SECURE,
    CONF_SERVICE_PREFIX,
    CONF_SERVICES,
    CONF_MAX_MSG_SIZE,
    CONF_SUBSCRIBE_EVENTS,
    DOMAIN,
    REMOTE_ID,
    DEFAULT_MAX_MSG_SIZE,
)
from .entity_filter import is_pattern
from .rest_api import (
    ApiProblem,
    CannotConnect,
    EndpointMissing,
    InvalidAuth,
    UnsupportedVersion,
    async_ask,
    async_get_discovery_info,
)

_LOGGER = logging.getLogger(__name__)

ADD_NEW_EVENT = "add_new_event"

FILTER_OPTIONS = [CONF_ENTITY_ID, CONF_UNIT_OF_MEASUREMENT, CONF_ABOVE, CONF_BELOW]


def _multi_select(options) -> SelectSelector:
    """A list that also accepts values it does not offer.

    The choices come from the remote as it is now. A saved value it no longer
    lists (a removed entity or service) must not block the form (#362).
    """
    return SelectSelector(
        SelectSelectorConfig(
            options=list(options), multiple=True, custom_value=True, mode=SelectSelectorMode.DROPDOWN
        )
    )


def _pick(names: Mapping[str, str], saved) -> SelectSelector:
    """Labels or areas of the remote, shown by name; a saved one the remote no longer has stays, by its ID."""
    options = {**{value: value for value in saved}, **names}
    return SelectSelector(
        SelectSelectorConfig(
            options=[SelectOptionDict(value=key, label=label)
                     for key, label in sorted(options.items(), key=lambda item: item[1].casefold())],
            multiple=True,
            mode=SelectSelectorMode.DROPDOWN,
        )
    )


def _names(message, key):
    """{id: name} of a registry list the remote sent; None when it refused (labels: before 2024.4)."""
    if not message.get("success", True):
        return None
    return {item[key]: item.get("name") or item[key] for item in message["result"]}


# What the forms ask the remote, to offer a choice.
STATES, LABELS, AREAS = "get_states", "config/label_registry/list", "config/area_registry/list"
ENTITIES = "config/entity_registry/list_for_display"
PREFIXES = (CONF_ENTITY_PREFIX, CONF_ENTITY_FRIENDLY_NAME_PREFIX)

# The two parts of the filter form, and the lists each one holds. Never also has the hidden entities.
FILTER_SECTIONS = {
    "include": (CONF_INCLUDE_DOMAINS, CONF_INCLUDE_INTEGRATIONS, CONF_INCLUDE_LABELS, CONF_INCLUDE_AREAS,
                CONF_INCLUDE_ENTITIES),
    "exclude": (CONF_EXCLUDE_DOMAINS, CONF_EXCLUDE_INTEGRATIONS, CONF_EXCLUDE_LABELS, CONF_EXCLUDE_AREAS,
                CONF_EXCLUDE_ENTITIES),
}


def _integrations(message):
    """The integrations that have entities in the registry the remote sent; none when it refused."""
    return sorted({item["pl"] for item in message["result"]["entities"]}) if message.get("success", True) else []


def _filter_schema(values, names, labels, areas, integrations):
    """The Only and Never parts of a form, filled with values. names: the entity IDs to choose from."""
    entities = sorted(names)
    domains = sorted({entity_id.split(".")[0] for entity_id in entities if not is_pattern(entity_id)})

    def field(key, selector):
        return vol.Optional(key, default=values.get(key) or vol.UNDEFINED), selector

    schema = {}
    for part, (domains_key, integrations_key, labels_key, areas_key, entities_key) in FILTER_SECTIONS.items():
        fields = [field(domains_key, _multi_select(domains)), field(integrations_key, _multi_select(integrations))]
        for key, choices in ((labels_key, labels), (areas_key, areas)):
            if choices is not None or values.get(key):  # an old remote has no label: no field, unless set in YAML
                fields.append(field(key, _pick(choices or {}, values.get(key) or [])))
        fields.append(field(entities_key, _multi_select(entities)))
        if part == "exclude":
            fields.append((vol.Optional(CONF_EXCLUDE_HIDDEN, default=bool(values.get(CONF_EXCLUDE_HIDDEN))), bool))
        schema[vol.Required(part)] = section(vol.Schema(dict(fields)), {"collapsed": False})
    return schema


def _read_filter(user_input):
    """The options the Only and Never parts hold, and the errors to show."""
    values = {key: value for part in FILTER_SECTIONS for key, value in user_input.get(part, {}).items()}
    for key in (CONF_INCLUDE_ENTITIES, CONF_EXCLUDE_ENTITIES):
        if key in values:
            values[key] = [value.strip().lower() for value in values[key]]
            if not all(valid_entity_id(value) or is_pattern(value) for value in values[key]):
                return values, {"base": "invalid_entity"}
    return values, {}


def _filter_str(index: int, filter_conf: Mapping[str, str | float]) -> str:
    entity_id = filter_conf.get(CONF_ENTITY_ID)  # YAML filters only hold the keys the user wrote
    unit = filter_conf.get(CONF_UNIT_OF_MEASUREMENT)
    above = filter_conf.get(CONF_ABOVE)
    below = filter_conf.get(CONF_BELOW)
    return f"{index + 1}. {entity_id}, unit: {unit}, above: {above}, below: {below}"


async def validate_input(hass: core.HomeAssistant, conf):
    """Validate the user input allows us to connect."""
    try:
        info = await async_get_discovery_info(
            hass,
            conf[CONF_HOST],
            conf[CONF_PORT],
            conf.get(CONF_SECURE, False),
            conf[CONF_ACCESS_TOKEN],
            conf.get(CONF_VERIFY_SSL, True),
        )
    except OSError as exc:
        raise CannotConnect() from exc
    except aiohttp.ClientError as exc:  # e.g. a login page answered instead of Home Assistant
        raise ApiProblem(describe_error(exc, conf[CONF_HOST])) from exc

    return {"title": info["location_name"], "uuid": info["uuid"]}


def _log_failure(message, err, host):
    """Log err without the address; an unexpected one with where it was raised (frames only: no values)."""
    where = "" if isinstance(err, HomeAssistantError) else "\n" + "".join(traceback.format_tb(err.__traceback__))
    _LOGGER.error("%s: %s%s", message, describe_error(err, host), where)


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Remote Home-Assistant."""

    VERSION = 1

    def __init__(self):
        """Initialize a new ConfigFlow."""
        self.prefill = {
            CONF_PORT: 8123,
            CONF_SECURE: True,
            CONF_MAX_MSG_SIZE: DEFAULT_MAX_MSG_SIZE,
        }
        self._title = None
        self._data: dict[str, Any] = {}
        self._choices = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        """Get options flow for this handler."""
        # config_entry internally set by OptionsFlow (read-only Property)
        return OptionsFlowHandler()

    async def async_step_user(self, user_input=None):
        """Handle the initial step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            if user_input[CONF_TYPE] == CONF_REMOTE:
                await self.async_set_unique_id(REMOTE_ID)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title="Remote instance", data=user_input
                )

            elif user_input[CONF_TYPE] == CONF_MAIN:
                return await self.async_step_connection_details()

            errors["base"] = "unknown"

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_TYPE): SelectSelector(
                        SelectSelectorConfig(
                            options=[CONF_REMOTE, CONF_MAIN],
                            translation_key="instance_type",
                            mode=SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
            errors=errors,
        )

    async def async_step_connection_details(self, user_input=None):
        """Handle the connection details step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            info, error = await self._async_try(user_input)
            if error:
                errors["base"] = error
            else:
                # Added by hand while the same instance waits under "Discovered": this flow wins,
                # Home Assistant ends the other one when the entry is created.
                await self.async_set_unique_id(info["uuid"], raise_on_progress=False)
                self._abort_if_unique_id_configured()
                self._title, self._data = info["title"], user_input
                return await self.async_step_relay()

        user_input = user_input or {}
        host = user_input.get(CONF_HOST, self.prefill.get(CONF_HOST) or vol.UNDEFINED)
        port = user_input.get(CONF_PORT, self.prefill.get(CONF_PORT) or vol.UNDEFINED)
        secure = user_input.get(
            CONF_SECURE, self.prefill.get(CONF_SECURE) or vol.UNDEFINED
        )
        max_msg_size = user_input.get(
            CONF_MAX_MSG_SIZE, self.prefill.get(CONF_MAX_MSG_SIZE) or vol.UNDEFINED
        )
        return self.async_show_form(
            step_id="connection_details",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_HOST, default=host): str,
                    vol.Required(CONF_PORT, default=port): int,
                    vol.Required(
                        CONF_ACCESS_TOKEN,
                        default=user_input.get(CONF_ACCESS_TOKEN, vol.UNDEFINED),
                    ): str,
                    vol.Required(CONF_MAX_MSG_SIZE, default=max_msg_size): int,
                    vol.Optional(CONF_SECURE, default=secure): bool,
                    vol.Optional(
                        CONF_VERIFY_SSL,
                        default=user_input.get(CONF_VERIFY_SSL, True),
                    ): bool,
                }
            ),
            errors=errors,
        )

    async def async_step_relay(self, user_input=None):
        """Prefixes and filters, asked before the first entity is created (#305)."""
        values: dict[str, Any] = {}
        errors: dict[str, str] = {}
        if user_input is not None:
            values, errors = _read_filter(user_input)
            values.update({key: user_input[key] for key in PREFIXES if user_input.get(key)})
            if not errors:
                return self.async_create_entry(title=self._title, data=self._data, options=values)

        if self._choices is None:
            answers = await async_ask(self.hass, self._data, (LABELS, AREAS, ENTITIES, STATES))  # the longest last
            refused = {"success": False}
            self._choices = (
                {state["entity_id"] for state in answers.get(STATES, refused).get("result") or []},
                _names(answers.get(LABELS, refused), "label_id"),
                _names(answers.get(AREAS, refused), "area_id"),
                _integrations(answers.get(ENTITIES, refused)),
            )
        return self.async_show_form(
            step_id="relay",
            data_schema=vol.Schema({
                **{vol.Optional(key, description={"suggested_value": values.get(key)}): str for key in PREFIXES},
                **_filter_schema(values, *self._choices),
            }),
            errors=errors,
        )

    async def _async_try(self, conf, expected_uuid=None):
        """Reach the remote with these details. Returns (its info, None) or (None, the error to show)."""
        try:
            info = await validate_input(self.hass, conf)
        except ApiProblem:
            return None, "api_problem"
        except CannotConnect:
            return None, "cannot_connect"
        except InvalidAuth:
            return None, "invalid_auth"
        except UnsupportedVersion:
            return None, "unsupported_version"
        except EndpointMissing:
            return None, "missing_endpoint"
        except Exception as err:  # pylint: disable=broad-except
            _log_failure("Unexpected error", err, conf[CONF_HOST])
            return None, "unknown"
        if expected_uuid is not None and info["uuid"] != expected_uuid:
            return None, "wrong_instance"  # the relayed entities belong to the other one
        return info, None

    def _abort_unless_editable(self, entry):
        if entry.unique_id == REMOTE_ID:
            return self.async_abort(reason="not_supported")
        if entry.source == config_entries.SOURCE_IMPORT:
            # YAML is read again at each start and would undo the change.
            return self.async_abort(reason="configured_in_yaml")
        return None

    def _save_and_reload(self, entry, data_updates, reason):
        """Reload once: the update listener already reloads a loaded entry whose data changed."""
        changed = self.hass.config_entries.async_update_entry(entry, data={**entry.data, **data_updates})
        if not changed or not entry.update_listeners:
            # Same token after a passing refusal, or an entry that is not loaded: no listener reloads it.
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return self.async_abort(reason=reason)

    async def async_step_reauth(self, entry_data):
        """The remote refused the token: ask for a new one."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None):
        entry = self._get_reauth_entry()
        if abort := self._abort_unless_editable(entry):
            return abort
        errors: dict[str, str] = {}
        if user_input is not None:
            conf = {**entry.data, CONF_ACCESS_TOKEN: user_input[CONF_ACCESS_TOKEN].strip()}  # copied with a space
            _, error = await self._async_try(conf, entry.unique_id)
            if not error:
                return self._save_and_reload(entry, {CONF_ACCESS_TOKEN: conf[CONF_ACCESS_TOKEN]}, "reauth_successful")
            errors["base"] = error
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_ACCESS_TOKEN): str}),
            description_placeholders={"name": entry.title},
            errors=errors,
        )

    async def async_step_reconfigure(self, user_input=None):
        """Change the address or the token of a remote, keeping its entities and options."""
        entry = self._get_reconfigure_entry()
        if abort := self._abort_unless_editable(entry):
            return abort
        errors: dict[str, str] = {}
        if user_input is not None:
            # Not shown in the form (screen shares, screenshots in issues): left empty, the saved one is kept.
            token = user_input.get(CONF_ACCESS_TOKEN, "").strip() or entry.data[CONF_ACCESS_TOKEN]
            user_input = {**user_input, CONF_ACCESS_TOKEN: token}
            _, error = await self._async_try(user_input, entry.unique_id)
            if not error:
                return self._save_and_reload(entry, user_input, "reconfigure_successful")
            errors["base"] = error
        current = {**entry.data, **(user_input or {})}
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_HOST, default=current[CONF_HOST]): str,
                    vol.Required(CONF_PORT, default=current[CONF_PORT]): int,
                    vol.Optional(CONF_ACCESS_TOKEN): str,
                    vol.Required(
                        CONF_MAX_MSG_SIZE, default=current.get(CONF_MAX_MSG_SIZE, DEFAULT_MAX_MSG_SIZE)
                    ): int,
                    vol.Optional(CONF_SECURE, default=current.get(CONF_SECURE, False)): bool,
                    vol.Optional(CONF_VERIFY_SSL, default=current.get(CONF_VERIFY_SSL, True)): bool,
                }
            ),
            description_placeholders={"name": entry.title},
            errors=errors,
        )

    async def async_step_zeroconf(self, discovery_info):
        """Handle instance discovered via zeroconf."""
        properties = discovery_info.properties
        port = discovery_info.port
        uuid = properties["uuid"]

        await self.async_set_unique_id(uuid)
        self._abort_if_unique_id_configured()

        if await async_get(self.hass) == uuid:
            return self.async_abort(reason="already_configured")

        url = properties.get("internal_url")
        if not url:
            url = properties.get("base_url")
        url = urlparse(url)

        self.prefill.update({  # keeps the default message size
            CONF_HOST: url.hostname,
            CONF_PORT: port,
            CONF_SECURE: url.scheme == "https",
        })

        # pylint: disable=no-member # https://github.com/PyCQA/pylint/issues/3167
        self.context["identifier"] = self.unique_id
        self.context["title_placeholders"] = {"name": properties["location_name"]}
        return await self.async_step_connection_details()

    async def async_step_import(self, user_input):
        """Handle import from YAML."""
        try:
            info = await validate_input(self.hass, user_input)
        except Exception as err:  # pylint: disable=broad-except
            _log_failure(f"import of YAML remote instance #{self.context.get('yaml_position')} failed", err, user_input[CONF_HOST])
            return self.async_abort(reason="import_failed")

        conf, options = async_yaml_to_config_entry(user_input)

        # Options cannot be set here, so store them in a special key and import them
        # before setting up an entry
        conf[CONF_OPTIONS] = options

        entry = await self.async_set_unique_id(info["uuid"], raise_on_progress=False)  # the YAML wins over a discovery
        if entry and not yaml_applies(entry, self.context.get("yaml_position")):
            return self.async_abort(reason="already_configured")
        self._abort_if_unique_id_configured(updates=conf)

        return self.async_create_entry(title=f"{info['title']} (YAML)", data=conf)


class OptionsFlowHandler(config_entries.OptionsFlow):
    """Handle options flow for the Home Assistant remote integration."""

    def __init__(self):
        """Initialize remote_homeassistant options flow."""
        # self.config_entry wird von Home Assistant gesetzt (read-only Property)
        self.filters: list[Any] | None = None
        self.events: set[Any] | None = None
        self.options: dict[str, Any] | None = None
        self._choices = None

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ):
        """Manage basic options."""
        if self.config_entry.unique_id == REMOTE_ID:
            return self.async_abort(reason="not_supported")
        if getattr(self.config_entry, "runtime_data", None) is None:  # disabled, or its setup failed
            return self.async_abort(reason="not_loaded")

        values = self.config_entry.options
        errors = {}
        if user_input is not None:
            values = user_input
            if selected := values.get("registry_metadata_entities"):
                selected = values["registry_metadata_entities"] = [value.strip().lower() for value in selected]
                if not all(valid_entity_id(value) for value in selected):
                    errors["registry_metadata_entities"] = "entity_id_only"
            if not errors:
                self.options = {
                    key: value for key, value in self.config_entry.options.items()
                    if key == "registry_metadata_entities"
                }
                self.options.update(values)
                return await self.async_step_domain_entity_filters()

        domains, entities = await self._domains_and_entities()
        domains = set(
            domains + self.config_entry.options.get(CONF_LOAD_COMPONENTS, [])
        )

        remote = self.config_entry.runtime_data

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_ENTITY_PREFIX,
                        description={
                            "suggested_value": values.get(CONF_ENTITY_PREFIX)
                        },
                    ): str,
                    vol.Optional(
                        CONF_ENTITY_FRIENDLY_NAME_PREFIX,
                        description={
                            "suggested_value": values.get(CONF_ENTITY_FRIENDLY_NAME_PREFIX)
                        },
                    ): str,
                    vol.Optional(
                        CONF_LOAD_COMPONENTS,
                        default=values.get(CONF_LOAD_COMPONENTS) or vol.UNDEFINED,
                    ): _multi_select(sorted(domains)),
                    vol.Required(
                        CONF_SERVICE_PREFIX,
                        default=values.get(CONF_SERVICE_PREFIX)
                        or slugify(self.config_entry.title),
                    ): str,
                    vol.Optional(
                        CONF_SERVICES,
                        default=values.get(CONF_SERVICES) or vol.UNDEFINED,
                    ): _multi_select(remote.proxy_services.services),
                    vol.Optional(
                        "registry_metadata_entities",
                        default=values.get("registry_metadata_entities") or vol.UNDEFINED,
                    ): _multi_select(entity_id for entity_id in entities if not is_pattern(entity_id)),
                    vol.Optional(
                        CONF_CAMERA_INTERVAL,
                        description={"suggested_value": values.get(CONF_CAMERA_INTERVAL)},
                    ): NumberSelector(
                        NumberSelectorConfig(min=0, max=3600, step=1, unit_of_measurement="s",
                                             mode=NumberSelectorMode.BOX)
                    ),
                    vol.Optional(CONF_RELAY_REPAIRS, default=values.get(CONF_RELAY_REPAIRS, True)): bool,
                }
            ),
            errors=errors,
        )

    async def async_step_domain_entity_filters(self, user_input=None):
        """What is relayed: "only" these (empty: everything), and "never" those, which wins."""
        values = self.config_entry.options
        errors = {}
        if self.options is not None and user_input is not None:
            values, errors = _read_filter(user_input)
            if not errors:
                self.options.update(values)
                return await self.async_step_general_filters()

        _, entities = await self._domains_and_entities()
        _, *others = await self._remote_choices()
        return self.async_show_form(
            step_id="domain_entity_filters",
            data_schema=vol.Schema(_filter_schema(values, entities, *others)),
            errors=errors,
        )

    async def async_step_general_filters(self, user_input=None):
        """Manage general entity filters."""
        if user_input is not None:
            # Continue to next step if entity id is not specified
            if CONF_ENTITY_ID not in user_input:
                # Each filter string is prefixed with a number (index in self.filter+1).
                # Extract all of them and build the final filter list.
                selected_indices = [
                    int(filter_item.split(".")[0]) - 1
                    for filter_item in user_input.get(CONF_FILTER, [])
                ]
                if self.options is not None:
                    self.options[CONF_FILTER] = [
                        self.filters[i] for i in selected_indices  # type: ignore
                    ]
                return await self.async_step_events()

            selected = user_input.get(CONF_FILTER, [])
            new_filter = {conf: user_input.get(conf) for conf in FILTER_OPTIONS}

            selected.append(_filter_str(len(self.filters), new_filter))  # type: ignore
            self.filters.append(new_filter)  # type: ignore
        else:
            self.filters = list(self.config_entry.options.get(CONF_FILTER, []))  # a copy: options changed in place are not saved
            selected = [
                _filter_str(i, filter_item)
                for i, filter_item in enumerate(self.filters)  # type: ignore
            ]

        if self.filters is None:
            self.filters = []
        strings = [
            _filter_str(i, filter_item)
            for i, filter_item in enumerate(self.filters)
        ]
        return self.async_show_form(
            step_id="general_filters",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_FILTER, default=selected): cv.multi_select(
                        strings
                    ),
                    vol.Optional(CONF_ENTITY_ID): str,
                    vol.Optional(CONF_UNIT_OF_MEASUREMENT): str,
                    vol.Optional(CONF_ABOVE): vol.Coerce(float),
                    vol.Optional(CONF_BELOW): vol.Coerce(float),
                }
            ),
        )

    async def async_step_events(self, user_input=None):
        """Manage event options."""
        if user_input is not None:
            if ADD_NEW_EVENT not in user_input and self.options is not None:
                self.options[CONF_SUBSCRIBE_EVENTS] = user_input.get(
                    CONF_SUBSCRIBE_EVENTS, []
                )
                return self.async_create_entry(title="", data=self.options)

            selected = user_input.get(CONF_SUBSCRIBE_EVENTS, [])
            if self.events is None:
                self.events = set()
            self.events.add(user_input[ADD_NEW_EVENT])
            selected.append(user_input[ADD_NEW_EVENT])
        else:
            self.events = set(
                self.config_entry.options.get(CONF_SUBSCRIBE_EVENTS) or []
            )
            selected = self._default(CONF_SUBSCRIBE_EVENTS)

        return self.async_show_form(
            step_id="events",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_SUBSCRIBE_EVENTS, default=selected
                    ): cv.multi_select(self.events),
                    vol.Optional(ADD_NEW_EVENT): str,
                }
            ),
        )

    def _default(self, conf):
        """Return default value for an option."""
        return self.config_entry.options.get(conf) or vol.UNDEFINED

    async def _remote_choices(self):
        """Entity IDs, labels, areas and integrations of the remote, read once per form.

        The link only gets the states that pass the filter: the entities are asked for here.
        Offline: the entities seen so far, and nothing else.
        """
        if self._choices is None:
            remote = self.config_entry.runtime_data
            names, labels, areas, integrations = set(remote._all_entity_names), None, None, []
            try:  # apart: a large remote over a slow link must not cost the label and area fields
                names = {state["entity_id"] for state in await remote._read_states()}
            except HomeAssistantError as err:
                _LOGGER.debug("%s: the form lists the entities it knows: %s", remote.log_name, err)
            try:
                labels = _names(await remote.call(LABELS), "label_id")
                areas = _names(await remote.call(AREAS), "area_id")
                integrations = _integrations(await remote.call(ENTITIES))
            except HomeAssistantError as err:
                _LOGGER.debug("%s: the form lists what it knows: %s", remote.log_name, err)
            self._choices = names, labels, areas, integrations
        return self._choices

    async def _domains_and_entities(self):
        """Return all entities and domains exposed by remote instance."""
        names, *_ = await self._remote_choices()

        # Include entities we have in the config explicitly, otherwise they will be
        # pre-selected and not possible to remove if they are no longer present on
        # the remote host.
        include_entities = set(
            self.config_entry.options.get(CONF_INCLUDE_ENTITIES, [])
        )
        exclude_entities = set(
            self.config_entry.options.get(CONF_EXCLUDE_ENTITIES, [])
        )
        entities = sorted(names | include_entities | exclude_entities)
        domains = sorted({entity_id.split(".")[0] for entity_id in entities if not is_pattern(entity_id)})
        return domains, entities
