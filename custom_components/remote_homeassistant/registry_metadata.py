"""Optional registry metadata; state delivery never waits for it."""
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity import EntityCategory

from .const import DOMAIN
from .registry_ids import SOURCE

OPTION = "registry_metadata_entities"
BACKUP = "registry_metadata"


class RegistryMetadata:
    """Mirror selected fields and remember their previous values for opt-out."""

    def __init__(self, hass, entry):
        self.hass = hass
        self.entry = entry
        self.selected = frozenset(entry.options.get(OPTION, []))
        self.entities = {}
        self.devices = None  # None: unread/refused; {}: successfully read, empty
        self.local_devices = {}
        self.restore_deselected()

    @property
    def enabled(self):
        return bool(self.selected)

    def snapshot(self, entities, devices):
        """Replace successful snapshots only; failed reads must not erase links."""
        if entities is not None:
            categories = entities["entity_categories"]
            self.entities = {}
            for row in entities["entities"]:
                index = row.get("ec")
                category = (
                    categories.get(str(index), categories.get(index))
                    if isinstance(categories, dict)
                    else categories[index] if isinstance(index, int) and 0 <= index < len(categories) else None
                )
                self.entities[row["ei"]] = {
                    "device_id": row.get("di"),
                    "entity_category": category,
                }
        # A refused device list must not clear an existing device association.
        self.devices = devices
        self.local_devices.clear()  # refresh device properties once per successful snapshot

    def device(self, remote_id):
        if not remote_id or remote_id not in self.devices:
            return None
        known = self.local_devices.get(remote_id)
        if known and dr.async_get(self.hass).async_get(known):  # else deleted here meanwhile
            return known
        source = self.devices[remote_id]
        device = dr.async_get(self.hass).async_get_or_create(
            config_entry_id=self.entry.entry_id,
            identifiers={(DOMAIN, f"{self.entry.unique_id}:device:{remote_id}")},
            name=source.get("name_by_user") or source.get("name"),
            manufacturer=source.get("manufacturer"),
            model=source.get("model"),
            sw_version=source.get("sw_version"),
            hw_version=source.get("hw_version"),
        )
        self.local_devices[remote_id] = device.id
        return device.id

    def removable(self, device):
        """A copied device the remote no longer has, or that groups nothing here: never the remote's own."""
        prefix = f"{self.entry.unique_id}:device:"
        remote_id = next((i[1].removeprefix(prefix) for i in device.identifiers
                          if i[0] == DOMAIN and i[1].startswith(prefix)), None)
        if remote_id is None:
            return False
        if self.devices is not None and remote_id not in self.devices:
            return True
        return not er.async_entries_for_device(er.async_get(self.hass), device.id, include_disabled_entities=True)

    def apply(self, source_id, local):
        """Update metadata only: never names, entity IDs, state values or controls."""
        source = self.entities.get(source_id)
        if source_id not in self.selected or source is None:
            return
        category = source.get("entity_category")
        fields = {
            "entity_category": EntityCategory(category) if category in ("config", "diagnostic") else None,
        }
        if self.devices is not None:
            fields["device_id"] = self.device(source.get("device_id"))
        registry = er.async_get(self.hass)
        options = dict(local.options.get(DOMAIN, {}))
        saved = dict(options.get(BACKUP, {}))
        original = dict(saved.get("original", {}))
        applied = dict(saved.get("applied", {}))
        # A changed local value belongs to the user, including on later refreshes.
        fields = {
            key: value for key, value in fields.items()
            if key not in applied or getattr(local, key) == applied[key]
        }
        for key, value in fields.items():
            original.setdefault(key, getattr(local, key))
            applied[key] = value
        options[BACKUP] = {
            "entry_id": self.entry.entry_id, "source_id": source_id,
            "original": original, "applied": applied,
        }
        # Save before changing fields so reload/restart can always undo our writes.
        registry.async_update_entity_options(local.entity_id, DOMAIN, options)
        registry.async_update_entity(local.entity_id, **fields)

    def restore_deselected(self):
        """Undo our fields on opt-out without overwriting later local edits."""
        registry = er.async_get(self.hass)
        for local in list(registry.entities.values()):
            options = dict(local.options.get(DOMAIN, {}))
            saved = options.get(BACKUP, {})
            source = options.get(SOURCE, saved.get("source_id"))  # its name on the remote now: it can have changed
            if saved.get("entry_id") != self.entry.entry_id or source in self.selected:
                continue
            fields = {
                key: value for key, value in saved["original"].items()
                if key != "config_entry_id" and getattr(local, key) == saved["applied"].get(key)
            }
            if fields.get("entity_category") is not None:
                fields["entity_category"] = EntityCategory(fields["entity_category"])
            if "device_id" in fields and fields["device_id"] is not None:
                if dr.async_get(self.hass).async_get(fields["device_id"]) is None:
                    fields["device_id"] = None  # original device removed while mirroring
            registry.async_update_entity(local.entity_id, **fields)
            options.pop(BACKUP)
            registry.async_update_entity_options(local.entity_id, DOMAIN, options or None)
