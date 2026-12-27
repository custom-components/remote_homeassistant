"""Mirror opted-in remote registry metadata without changing entity identities."""
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity import EntityCategory


class RegistryMetadata:
    """Metadata belongs to a remote connection, never to its actuator controls."""

    def __init__(self, hass, entry):
        self.hass = hass
        self.entry = entry
        self.selected = frozenset(entry.options.get("registry_metadata_entities", []))
        self.names = dict(entry.options.get("registry_metadata_names", {}))
        self.entities = {}
        self.devices = {}
        self.local_devices = {}

    @property
    def enabled(self):
        return bool(self.selected)

    def device(self, remote_id):
        if not remote_id or remote_id not in self.devices:
            return None
        if remote_id in self.local_devices:
            return self.local_devices[remote_id]
        source = self.devices[remote_id]
        registry = dr.async_get(self.hass)
        device = registry.async_get_or_create(
            config_entry_id=self.entry.entry_id,
            identifiers={("remote_homeassistant", f"{self.entry.unique_id}:device:{remote_id}")},
            name=source.get("name_by_user") or source.get("name"),
            manufacturer=source.get("manufacturer"),
            model=source.get("model"),
            sw_version=source.get("sw_version"),
            hw_version=source.get("hw_version"),
        )
        self.local_devices[remote_id] = device.id
        return device.id

    def registration(self, source_id, attributes):
        """Return registry properties only for explicitly selected entities."""
        if source_id not in self.selected:
            return {}
        source = self.entities.get(source_id)
        if source is None:
            return {}
        category = source.get("entity_category")
        category = EntityCategory(category) if category in ("config", "diagnostic") else None
        properties = {
            "config_entry": self.entry,
            "device_id": self.device(source.get("device_id")),
            "entity_category": category,
            "has_entity_name": False,
        }
        name = self.names.get(source_id)
        if name:
            attributes["friendly_name"] = name
        return properties
