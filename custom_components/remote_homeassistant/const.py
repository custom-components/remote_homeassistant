"""Constants used by integration."""

CONF_OPTIONS = "options"
CONF_REMOTE_INFO = "remote_info"
CONF_LOAD_COMPONENTS = "load_components"
CONF_SERVICE_PREFIX = "service_prefix"
CONF_SERVICES = "services"

CONF_FILTER = "filter"
CONF_SECURE = "secure"
CONF_API_PASSWORD = "api_password"
CONF_SUBSCRIBE_EVENTS = "subscribe_events"
CONF_ENTITY_PREFIX = "entity_prefix"
CONF_ENTITY_FRIENDLY_NAME_PREFIX = "entity_friendly_name_prefix"
CONF_MAX_MSG_SIZE = "max_message_size"
CONF_CAMERA_INTERVAL = "camera_interval"  # seconds between two images asked of the remote
CONF_RELAY_REPAIRS = "relay_repairs"  # on unless turned off

CONF_INCLUDE_DOMAINS = "include_domains"
CONF_INCLUDE_ENTITIES = "include_entities"
CONF_EXCLUDE_DOMAINS = "exclude_domains"
CONF_EXCLUDE_ENTITIES = "exclude_entities"
CONF_INCLUDE_LABELS = "include_labels"
CONF_EXCLUDE_LABELS = "exclude_labels"
CONF_INCLUDE_AREAS = "include_areas"
CONF_EXCLUDE_AREAS = "exclude_areas"
CONF_INCLUDE_INTEGRATIONS = "include_integrations"
CONF_EXCLUDE_INTEGRATIONS = "exclude_integrations"
CONF_EXCLUDE_HIDDEN = "exclude_hidden"

CONF_MAIN = "main"  # translation keys of the first screen (selector.instance_type)
CONF_REMOTE = "remote"

DOMAIN = "remote_homeassistant"

REMOTE_ID = "remote"

# replaces 'from homeassistant.core import SERVICE_CALL_LIMIT'
SERVICE_CALL_LIMIT = 10

# All the states (or actions) of a large remote over a slow upload (4G, ADSL): far more than a command.
# Only a remote that never answers ends here; a dead link is caught by the heartbeat.
LIST_TIMEOUT = 300

DEFAULT_MAX_MSG_SIZE = 16*1024*1024
