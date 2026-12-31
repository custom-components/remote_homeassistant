"""The entity ID each relayed entity has here: the one of its registry entry.

The unique ID of an entry stays what every 4.x computes, `<remote's instance ID>_<prefix + remote entity ID>`: 4.8 finds
its entries again. When the prefix, or the name on the remote, changes, the entry is rewritten instead of leaving it
for a new one, so its settings and its history follow. What the unique ID cannot tell is in the options of the entry.
"""
from __future__ import annotations

import logging
import re
from contextlib import contextmanager

from homeassistant.components.homeassistant import exposed_entities
from homeassistant.core import CoreState
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import slugify

from .const import CONF_ENTITY_PREFIX, DOMAIN

_LOGGER = logging.getLogger(__name__)

SOURCE = "source"  # entity ID on the remote
SOURCE_ID = "source_id"  # id of its entry in the remote's registry, None when it has none: survives a rename there
GIVEN = "given"  # the entity ID the integration gave: another one now is the user's choice. Missing: not decided yet
GONE = "gone"  # not in the last list of the remote; without a source: left by an older prefix
WAS = "was"  # the entity ID in use before 4.9, taken by another remote's entity
CHOSEN = "chosen"  # the name the user gave before 4.9, which never got the state
OWN_OPTIONS = (SOURCE, SOURCE_ID, GIVEN, GONE, WAS, CHOSEN)
COPIED = "registry_metadata"  # what registry_metadata.py copied: restored without its device when it was deleted here
NOTED_PREFIX = "noted_prefix"  # in the data of the config entry
NO_ANSWER = ""  # instead of a source_id: the remote did not tell
ISSUES = {"ids_changed": WAS, "renames_reset": CHOSEN}
MAX_LINES = 50


def _options(entry):
    return entry.options.get(DOMAIN) or {}


def _is_relayed(entry):
    """Not the entry of a sensor of this integration: its unique ID starts with the whole instance ID."""
    return entry.platform == DOMAIN and entry.unique_id[16:17] == "_"


def _save(registry, entry, drop=(), **fields):
    options = {key: value for key, value in _options(entry).items() if key not in drop} | fields
    if options != _options(entry):
        registry.async_update_entity_options(entry.entity_id, DOMAIN, options or None)


def _entries_of(registry, config_entry):
    start = f"{config_entry.unique_id[:16]}_"
    return [e for e in registry.entities.values() if e.platform == DOMAIN and e.unique_id.startswith(start)]


def note_sources(hass, config_entry):
    """Before a prefix changed in YAML applies: write which entity of the remote each entry from before 4.9 is for.

    Home Assistant saves a new prefix after a second, the registry up to three minutes later: the prefix used here is
    saved with the first, until Home Assistant starts with the notes. Else a power cut in between loses the settings.
    """
    registry = er.async_get(hass)
    prefix, data = config_entry.options.get(CONF_ENTITY_PREFIX, ""), dict(config_entry.data)
    entries, used = _entries_of(registry, config_entry), data.pop(NOTED_PREFIX, prefix)
    if any(SOURCE in _options(entry) for entry in entries):
        used = prefix  # the registry was saved with the notes: what has none is newer, from a return to 4.8
    noted = hass.data.setdefault(f"{DOMAIN}_noted", set())  # since Home Assistant started: maybe not saved yet
    for entry in entries:
        if SOURCE in _options(entry) or GONE in _options(entry):
            continue
        noted.add(config_entry.entry_id)
        domain, _, object_id = entry.unique_id[17:].partition(".")
        if not object_id.startswith(used):
            _save(registry, entry, **{GONE: True})
        else:
            _save(registry, entry, **{SOURCE: f"{domain}.{object_id[len(used):]}"})
    if config_entry.entry_id in noted:
        data[NOTED_PREFIX] = config_entry.data.get(NOTED_PREFIX, prefix)
    hass.config_entries.async_update_entry(config_entry, data=data)


def forget(hass, config_entry):
    """The remote is removed: so are its entries from before 4.9 not seen since. Home Assistant removes the others."""
    registry = er.async_get(hass)
    for entry in _entries_of(registry, config_entry):
        if entry.config_entry_id != config_entry.entry_id:
            registry.async_remove(entry.entity_id)


@contextmanager
def ids_in_use(hass, config_entry):
    """While the Connectivity sensor gets its ID, once: not one where a renamed entity from before 4.9 has its state."""
    registry, held = er.async_get(hass), []
    if registry.async_get_entity_id("binary_sensor", DOMAIN, f"{config_entry.unique_id}_connectivity") is None:
        device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, f"remote_{config_entry.unique_id}")})
        name = device and (device.name_by_user or device.name) or config_entry.title
        for entry in registry.entities.values():
            if _is_relayed(entry) and not {GIVEN, GONE} & _options(entry).keys():
                entity_id = RelayedIds._first_id(entry)
                if (entity_id.startswith(f"binary_sensor.{slugify(name)}_") and registry.async_get(entity_id) is None
                        and hass.states.async_available(entity_id)):
                    hass.states.async_reserve(entity_id)
                    held.append(entity_id)
    try:
        yield
    finally:
        for entity_id in held:
            if hass.states.get(entity_id) is None:  # else another remote came up in the meantime
                hass.states.async_remove(entity_id)


def delete_issues(hass, config_entry):
    for issue in ISSUES:
        ir.async_delete_issue(hass, DOMAIN, f"{config_entry.entry_id}_{issue}")


class RelayedIds:
    """The registry entries of one remote's entities."""

    _renaming = False  # shared by the remotes: the renames made here are not the user's

    def __init__(self, hass, config_entry, remote):
        self._hass = hass
        self._entry = config_entry
        self._remote = remote
        self._registry = er.async_get(hass)
        self._prefix = config_entry.options.get(CONF_ENTITY_PREFIX, "")
        self._entries = {}  # remote entity_id -> id of its registry entry
        self._removed = set()  # removed on the remote: if one comes back, it can be another entity
        self._new = {}  # those without an entry -> what the remote's registry had said when they were looked for
        self._ask = set()  # one that was gone has this name: is it that one?
        self._late = set()  # new prefix or name, applied once Home Assistant has started
        self._listed = set()
        self._knows_source_ids = any(_options(entry).get(SOURCE_ID) for entry in _entries_of(self._registry, config_entry))
        self._to_report = set()
        self._to_show = set(ISSUES.values())  # not saved by Home Assistant: it would add them to the diagnostics

    # What the link asks

    def entry(self, source):
        entry_id = self._entries.get(source)
        return self._registry.entities.get_entry(entry_id) if entry_id else None  # None too once the user deleted it

    def __contains__(self, source):
        return self.entry(source) is not None

    def attached(self):
        return set(self._entries)

    def entity_id(self, source):
        """The ID its state is written to. None: not attached, or a local entity has that ID."""
        if (entry := self.entry(source)) is None:
            return None
        if GIVEN in _options(entry):
            return entry.entity_id
        used = self._first_id(entry)
        return None if self._remote._is_local_entity(used) else used

    def source_at(self, entity_id):
        """The entity whose state is written to this ID."""
        entry = self._registry.async_get(entity_id)
        source = _options(entry).get(SOURCE) if entry else None
        if source in self._entries and self.entity_id(source) == entity_id:
            return source
        return next((source for source in self._entries if self.entity_id(source) == entity_id), None)

    def must_ask(self, source):
        """Whether an entity without an entry can be one of those known: renamed on the remote, or back."""
        return self._knows_source_ids or source in self._removed or source in self._ask

    def automatic_id(self, source):
        domain, _, object_id = source.partition(".")
        return f"{domain}.{self._prefix}{object_id}"

    def last_id(self, source):
        """The ID of an entity that may be missing now: the one it had, or would have. None: another relayed one has it.

        A local entity with that ID can be the very one: the remote relays it from here.
        """
        if (entity_id := self.entity_id(source)) is not None:
            return entity_id
        entity_id = self.automatic_id(source).lower()
        entry = self._registry.async_get(
            self._registry.async_get_entity_id(source.partition(".")[0], DOMAIN, self._unique_id(source)) or "")
        if entry is not None and GIVEN in (options := _options(entry)) and options.get(SOURCE, source) == source:
            return entry.entity_id
        holder = self._registry.async_get(entity_id)
        return None if holder is not None and holder is not entry and _is_relayed(holder) else entity_id

    def source_id(self, source):
        """What the remote told of it before: the id of its registry entry there."""
        return _options(entry).get(SOURCE_ID) if (entry := self.entry(source)) else None

    def by_source_id(self):
        """The entity attached to each entry the remote told the id of. None: one missing from its list for now."""
        used = {entry_id: source for source, entry_id in self._entries.items()}
        return {
            source_id: used.get(entry.id) for entry in _entries_of(self._registry, self._entry)
            if (source_id := _options(entry).get(SOURCE_ID)) and (entry.id in used or GONE not in _options(entry))
        }

    def source_ids(self):
        """What the remote told before of the entity with each name."""
        entries = [*_entries_of(self._registry, self._entry), *filter(None, map(self.entry, self._entries))]
        return {options.get(SOURCE): options.get(SOURCE_ID) for options in map(_options, entries)}

    def to_ask(self):
        """The entities whose source_id is not known, or not sure: one that is missing can have the name of another."""
        used = set(self._entries.values())
        # shortcut: names exchanged on the remote during an outage are not seen, ask for all of them each time if needed
        if any(entry.id not in used and GONE not in (options := _options(entry)) and SOURCE in options
               and options[SOURCE] not in self._listed for entry in _entries_of(self._registry, self._entry)):
            return self.attached()
        return self.without_source_id()

    def settled(self):
        """The IDs that only these entities write to."""
        return {entry.entity_id for source in self._entries if (entry := self.entry(source)) and GIVEN in _options(entry)}

    def without_source_id(self):
        return {source for source in self._entries if (entry := self.entry(source)) and SOURCE_ID not in _options(entry)}

    def set_source_id(self, source, source_id):
        if (entry := self.entry(source)) is not None:
            _save(self._registry, entry, **{SOURCE_ID: source_id})
            self._knows_source_ids |= source_id is not None

    def set_listed(self, sources):
        self._listed = set(sources)

    def release(self, source):
        """Removed on the remote, or left out by a filter: its entry stays."""
        self._entries.pop(source, None)
        self._late.discard(source)
        self._removed.add(source)
        self._new.clear()

    def mark_gone(self, held):
        """The whole list is attached: what is left is not on the remote now."""
        used = set(self._entries.values())
        for entry in _entries_of(self._registry, self._entry):
            options = _options(entry)
            if entry.id not in used and GONE not in options and options.get(SOURCE) not in held:
                _save(self._registry, entry, **{GONE: True})

    def register(self, source, name, source_ids):
        """A new entity of the remote."""
        domain, _, object_id = self.automatic_id(source).partition(".")
        unique_id, wanted = self._unique_id(source), self.automatic_id(source).lower()
        if self._late and self._registry.async_get_entity_id(domain, DOMAIN, unique_id):
            self.follow_late()  # one that waits for its new prefix still has this unique ID
        if other := self._registry.async_get_entity_id(domain, DOMAIN, unique_id):
            # Of an entity that is gone, with the prefix of then: it keeps its settings, in case it comes back
            left = self._registry.async_get(other)
            left = self._registry.async_update_entity(other, new_unique_id=f"{unique_id}#{left.id}")
            _save(self._registry, left, **{GIVEN: _options(left).get(GIVEN, other)})
        holder = self._registry.async_get(wanted)
        if holder is not None and _is_relayed(holder) and self._is_left_over(holder):
            if self._is_mine(holder):
                self._make_room(holder)
            else:  # the remote was reinstalled, or added again: its line, with its settings
                _save(self._registry, holder, drop=OWN_OPTIONS)
                self._registry.async_update_entity(wanted, new_unique_id=unique_id, disabled_by=None, hidden_by=None)
        if self._registry.async_get(wanted) is None:
            self._remote.remove_state(wanted)  # its entry was deleted: else the new one gets `_2`
        entry = self._registry.async_get_or_create(
            domain, DOMAIN, unique_id, suggested_object_id=object_id, config_entry=self._entry, original_name=name)
        self._entries[source] = entry.id
        self._new.pop(source, None)
        is_new = GIVEN not in _options(entry)  # Home Assistant can restore one that was deleted, options included
        if (is_new and entry.entity_id != wanted and self._registry.async_get(wanted) is None
                and not self._remote._is_local_entity(wanted) and self._rename(source, wanted)):
            entry = self.entry(source)  # deleted before 4.9, when its ID was not the one in use
        fields = {SOURCE: source, **({GIVEN: entry.entity_id} if is_new else {})}
        if (source_id := source_ids.get(source, NO_ANSWER)) != NO_ANSWER:
            fields[SOURCE_ID] = source_id
            self._knows_source_ids |= source_id is not None
        _save(self._registry, entry, drop=(GONE, COPIED), **fields)
        if is_new and entry.entity_id != wanted:
            _LOGGER.warning("%s: %s shown as %s, because %s belongs to another entity", self._remote.log_name,
                            domain, self._remote._describe(entry.entity_id), self._remote._describe(wanted))
        return self.entry(source)

    def attach(self, sources, source_ids):
        """Find the entries of these entities of the remote, and give each one its ID.

        source_ids has what the remote's registry answered. An entity whose entry is not certain without that
        answer is left out: the link asks, then attaches it.
        """
        sources = [
            source for source in sources
            if source not in self and (source not in self._new or self._new[source] != source_ids.get(source, False))
        ]
        if not sources:
            return
        used, live, gone = set(self._entries.values()), {}, {}
        for entry in _entries_of(self._registry, self._entry):
            if entry.id in used:
                continue
            options = _options(entry)
            index = gone if GONE in options else live
            index["id", options.get(SOURCE_ID)] = index["source", options.get(SOURCE)] = entry
            index["key" if SOURCE in options else "old key", entry.unique_id] = entry
        found = {}

        def look(index, kind, value):
            for source in sources:
                if source in found:
                    continue
                entry = index.get((kind, value(source)))
                if entry is None or entry.id in used or value(source) is None:
                    continue
                if kind == "key" and _options(entry).get(SOURCE, source) != source:
                    continue  # the prefix of now makes the ID another entity had
                if (index is gone or source in self._removed) and source not in source_ids:
                    self._ask.add(source)
                    continue
                found[source] = entry
                used.add(entry.id)

        # Each rule for all of them before the next: the result does not depend on their order.
        for index in (live, gone):
            look(index, "id", source_ids.get)
        for index in (live, gone):
            look(index, "key", self._unique_id)
            look(index, "source", str)
            look(index, "old key", self._unique_id)  # no source: the line of an older prefix, without the settings of now
        for source, entry in found.items():
            self._entries[source] = entry.id
            self._removed.discard(source)
            self._adopt(source, entry, source_ids)
        self._new.update({source: source_ids.get(source, False) for source in sources if source not in found})
        self._decide(found)
        self._follow([source for source in found if self.entry(source).unique_id != self._unique_id(source)])

    def _adopt(self, source, entry, source_ids):
        fields, changes = {SOURCE: source}, {}
        if (source_id := source_ids.get(source, NO_ANSWER)) != NO_ANSWER:
            fields[SOURCE_ID] = source_id
            self._knows_source_ids |= source_id is not None
        if entry.domain == "camera" and GIVEN not in _options(entry):
            if entry.config_entry_id is not None:  # since 4.7 a camera has the ID of its entry, a chosen one included
                first = self._first_id(entry)
                fields[GIVEN] = first if self._chosen(entry.entity_id, first) else entry.entity_id
            elif entry.disabled_by is not None:  # 4.6 wrote its state all the same
                changes["disabled_by"] = None
        if entry.config_entry_id != self._entry.entry_id:
            changes["config_entry_id"] = self._entry.entry_id
        if changes:
            entry = self._registry.async_update_entity(entry.entity_id, **changes)
        _save(self._registry, entry, drop=(GONE,), **fields)

    # Entries from before 4.9: the state was under the automatic ID, whatever the registry said. That ID stays.

    def decide(self):
        """Another remote is up: decide what waited for it. True when an entity changed its ID."""
        before = {source: self.entity_id(source) for source in self._entries}
        self._decide(before)
        self._follow([source for source in before if (entry := self.entry(source)) and entry.unique_id != self._unique_id(source)])
        return any(self.entity_id(source) != entity_id for source, entity_id in before.items())

    def _decide(self, sources):
        undecided = [s for s in sources if (entry := self.entry(s)) and GIVEN not in _options(entry)]
        if not undecided:
            return
        # What a new entity, or one not decided yet, will have: not to be given to another one
        reserved = {self.automatic_id(listed).lower() for listed in self._listed} | {
            self._first_id(entry) for entry in self._registry.entities.values()
            if _is_relayed(entry) and GONE not in _options(entry)}
        # The swaps come first: a rename takes along the history of the old ID, which can be another entity's.
        for last in (False, True):
            for source in undecided:
                if GIVEN not in _options(self.entry(source)):
                    self._decide_one(source, last, reserved)

    def _decide_one(self, source, last, reserved):
        entry = self.entry(source)
        used = self._first_id(entry)
        holder = self._registry.async_get(used)
        if entry.entity_id == used:
            self._give(entry)
        elif holder is None and not self._remote._is_local_entity(used):
            if not last:
                return
            exposed = self._exposed(used)
            # Hidden or disabled was the dead line, not the entity in use
            if self._rename(source, used, disabled_by=None, hidden_by=None):
                self._expose(used, exposed)
                self._give(self.entry(source), **self._chosen(entry.entity_id, used))
        elif holder is None or not _is_relayed(holder):  # a local entity: not relayed, except a camera, under its ID
            if entry.domain == "camera":
                self._give(entry)
        elif GIVEN in _options(holder) and (
                (owner := self._owner(holder)) or self._is_mine(holder) and not self._is_left_over(holder)):
            if last:
                self._yield_id(source, entry, used, reserved)
        elif (owner := self._owner(holder)) or self._is_left_over(holder):  # it is not where the state of that one was
            self._swap(source, entry, holder, owner)
            self._give(self.entry(source), **self._chosen(entry.entity_id, used))
        elif last and entry.domain == "camera":  # not a plain state: it cannot write under the ID of another entry
            self._yield_id(source, entry, used, reserved)
        # else its remote did not list it yet: both write there, as before 4.9

    @staticmethod
    def _chosen(old, used):
        return {} if re.fullmatch(rf"{re.escape(used)}(_\d+)+", old) else {CHOSEN: old}

    def _give(self, entry, **fields):
        _save(self._registry, entry, **{GIVEN: entry.entity_id, **fields})
        if fields:
            self._to_report |= set(fields)

    def _yield_id(self, source, entry, used, reserved):
        """Two remotes wrote to the same ID: the other one has it in the registry."""
        new = entry.entity_id
        if new in reserved or re.fullmatch(rf"{re.escape(used)}(_\d+){{2,}}", new):
            new = self._available(used, reserved)
        if not self._rename(source, new, disabled_by=None, hidden_by=None):
            return
        self._remote.leave_id(used)
        self._give_beside(source, used)

    def _give_beside(self, source, used):
        entry = self.entry(source)  # a name the user chose has effect from now on: it is not an automatic ID
        self._give(entry, **{WAS: used, **({GIVEN: used} if self._chosen(entry.entity_id, used) else {})})

    def _swap(self, source, entry, holder, owner):
        """The entry with the ID in use has its settings and history, and the unique ID of another entity: swap those.

        A rename would take them away with it.
        """
        used, other = holder.entity_id, entry.entity_id
        ours = {key: value for key, value in _options(entry).items() if key in OWN_OPTIONS}
        theirs = {key: value for key, value in _options(holder).items() if key in OWN_OPTIONS}
        if theirs.get(GIVEN) == used:
            theirs[GIVEN] = other
        changes = {}
        if entry.domain == "camera" and holder.disabled_by is not None and holder.config_entry_id is None:
            changes["disabled_by"] = None  # as in _adopt
        update = self._registry.async_update_entity
        update(other, new_unique_id=f"{entry.unique_id}#")
        # Directly from one to the other: HomeKit follows the previous unique ID to keep the accessory
        update(used, new_unique_id=entry.unique_id, config_entry_id=self._entry.entry_id, **changes)
        update(other, new_unique_id=holder.unique_id, config_entry_id=holder.config_entry_id)
        _save(self._registry, self._registry.async_get(used), drop=OWN_OPTIONS, **{**ours, GIVEN: used})
        _save(self._registry, self._registry.async_get(other), drop=OWN_OPTIONS, **theirs)
        self._entries[source] = holder.id
        if owner:
            ids, their_source = owner
            ids._entries[their_source] = entry.id
        self._new.clear()

    # After: an automatic ID follows the prefix and the name on the remote, a chosen one stays

    def follow_late(self):
        """Home Assistant has started: before, 2024.12 would not move the history. True when some had to wait."""
        late, self._late = self._late, set()
        self._follow([source for source in late if source in self], now=True)
        return bool(late)

    def _follow(self, sources, now=False):
        now = now or self._hass.state is CoreState.running
        force = False
        while sources:  # one can wait for the ID or unique ID another one leaves
            moving = {self._entries[source] for source in sources}
            waiting = [source for source in sources if not self._follow_one(source, now, moving, force)]
            force = len(waiting) == len(sources)  # they exchange theirs
            sources = waiting

    def _follow_one(self, source, now, moving_ids, force):
        entry, unique_id = self.entry(source), self._unique_id(source)
        target, used = self.automatic_id(source).lower(), self._first_id(entry)
        if GIVEN not in _options(entry):
            if target == used:
                return True  # not decided: when the other remote is up
            if now:  # its new prefix, or name, parts it from the other remote's entity
                if self._chosen(entry.entity_id, used):
                    self._give_beside(source, used)
                else:
                    self._give(entry)
                entry = self.entry(source)
        given = _options(entry).get(GIVEN, entry.entity_id)
        renames = given == entry.entity_id != target
        if renames and not now:
            self._late.add(source)
            return True
        holders = [
            holder for holder in (
                self._registry.async_get(self._registry.async_get_entity_id(entry.domain, DOMAIN, unique_id) or ""),
                self._registry.async_get(target) if renames else None,
            ) if holder is not None and holder.id != entry.id
        ]
        if not force and any(holder.id in moving_ids for holder in holders):
            return False
        old, previous = entry.unique_id, holders[0] if holders and holders[0].unique_id == unique_id else None
        if previous is not None:
            self._registry.async_update_entity(previous.entity_id, new_unique_id=f"{unique_id}#")
        if (camera := self._remote.cameras.get(source)) is not None:
            camera._attr_unique_id = unique_id  # Home Assistant adds it again after a rename, by its unique ID
        self._registry.async_update_entity(entry.entity_id, new_unique_id=unique_id)
        if previous is not None and previous.id not in moving_ids:
            self._registry.async_update_entity(previous.entity_id, new_unique_id=old)
        if not renames:
            return True
        holder = self._registry.async_get(target)
        if holder is not None and _is_relayed(holder) and (holder.id in moving_ids or self._is_left_over(holder)):
            self._make_room(holder)
        if (self._registry.async_get(target) is None and not self._remote._is_local_entity(target)
                and self._rename(source, target)):
            self._give(self.entry(source))
        else:
            _LOGGER.warning("%s: %s keeps its ID, because %s belongs to another entity", self._remote.log_name,
                            self._remote._describe(entry.entity_id), self._remote._describe(target))
        return True

    def _make_room(self, holder):
        """A leftover has the ID: here its history is only its own, and leaves with it."""
        self._remote.remove_state(holder.entity_id)
        new = self._available(holder.entity_id)
        RelayedIds._renaming = True
        try:
            moved = self._registry.async_update_entity(holder.entity_id, new_entity_id=new)
        except ValueError:
            return
        finally:
            RelayedIds._renaming = False
        if _options(moved).get(GIVEN, holder.entity_id) == holder.entity_id:
            _save(self._registry, moved, **{GIVEN: new})

    def renamed(self, entry_id, old):
        """An entry was renamed: the state follows when it is one of this remote, renamed by the user."""
        if RelayedIds._renaming:
            return
        source = next((source for source, known in self._entries.items() if known == entry_id), None)
        if source is None:
            entry = self._registry.entities.get_entry(entry_id)
            if _is_relayed(entry) and self._is_mine(entry) and GIVEN not in _options(entry):
                _save(self._registry, entry, **{GIVEN: old})  # chosen, whenever it is relayed again
            return
        used, entry = old, self.entry(source)
        if GIVEN not in _options(entry):
            used = self._first_id(entry)
            _save(self._registry, entry, **{GIVEN: old})
            self._remote.remove_state(old)  # the unavailable line
        # Once the recorder has heard of the rename too: it refuses to move the history to an ID that has a state.
        self._hass.loop.call_soon(self._remote.move_state, used, entry.entity_id)

    def deleted(self, entity_id):
        """The user deleted an entry. With an automatic ID its state can stay: the next change makes a new entry."""
        if entity_id not in {self.automatic_id(source).lower() for source in self._entries}:
            self._remote.remove_state(entity_id)

    # Tools

    def _unique_id(self, source):
        return f"{self._entry.unique_id[:16]}_{self.automatic_id(source)}"

    @staticmethod
    def _first_id(entry):
        """The ID versions before 4.9 wrote the state to."""
        return entry.unique_id[17:].lower()

    def _available(self, entity_id, reserved=()):
        number = 2
        while (candidate := f"{entity_id}_{number}") in reserved or self._registry.async_get(candidate) or (
                self._hass.states.get(candidate)):
            number += 1
        return candidate

    def _owner(self, entry):
        """The remote's entity attached to an entry: (its RelayedIds, its ID on the remote)."""
        source = _options(entry).get(SOURCE)
        return next(((remote.ids, source) for remote in self._remote.all_remotes()
                     if remote.ids._entries.get(source) == entry.id), None)

    def _is_mine(self, entry):
        return entry.unique_id.startswith(f"{self._entry.unique_id[:16]}_")

    def _is_left_over(self, entry):
        """Nothing will write to it again. Not said of an entity of another remote that is only missing now."""
        options = _options(entry)
        if self._owner(entry):
            return False
        if self._is_mine(entry):
            if options.get(GIVEN, entry.entity_id) != entry.entity_id:
                return False  # the user chose this ID, and the entity can come back
            source = options.get(SOURCE)
            return source not in self._listed or source in self._entries  # else the link still asks about it
        return GONE in options and SOURCE not in options or not any(
            (other.unique_id or "").startswith(entry.unique_id[:16])
            for other in self._hass.config_entries.async_entries(DOMAIN))

    def _rename(self, source, new, **changes):
        entry = self.entry(source)
        old = entry.entity_id
        if new == old:
            self._registry.async_update_entity(old, **changes)
            return True
        # The registry refuses an ID that has a state, and the recorder to move the history to one
        there, last = self._remote.remove_state(new), self._remote.remove_state(old)
        RelayedIds._renaming = True
        try:
            self._registry.async_update_entity(old, new_entity_id=new, **changes)
        except ValueError as err:
            _LOGGER.warning("%s: could not rename an entity: %s", self._remote.log_name, self._remote._describe(err))
            states = {new: there, old: last}
        else:
            states = {new: last or there}
        finally:
            RelayedIds._renaming = False
        for entity_id, state in states.items():
            if state is not None:
                self._remote.write_state(entity_id, state)
        return len(states) == 1

    def _exposed(self, entity_id):
        """Its settings for the voice assistants, which Home Assistant keeps apart while the ID has no entry."""
        try:
            return exposed_entities.async_get_entity_settings(self._hass, entity_id)
        except (HomeAssistantError, KeyError):
            return {}  # none, or that component is not loaded

    def _expose(self, entity_id, settings):
        for assistant, options in settings.items():
            for key, value in options.items():
                exposed_entities.async_set_assistant_option(self._hass, assistant, entity_id, key, value)

    def report(self):
        """Tell the user, once per change, which IDs changed at the update and which renames were left out."""
        for issue, option in ISSUES.items():
            is_new = option in self._to_report
            if not is_new and option not in self._to_show:
                continue
            lines = sorted(
                f"- `{options[WAS]}` → `{entry.entity_id}`" if option == WAS
                else f"- `{entry.entity_id}` (`{options[CHOSEN]}`)"
                for entry in _entries_of(self._registry, self._entry)
                if option in (options := _options(entry)) and (option == WAS or options.get(GIVEN) == entry.entity_id)
            )
            if not lines:
                continue
            if is_new:
                _LOGGER.warning("%s: %s:\n%s", self._remote.log_name,
                                "entity IDs changed, another remote uses the same" if option == WAS
                                else "renamed before 4.9 without effect, the ID in use is kept (the name chosen)",
                                self._remote._describe("\n".join(lines)))
                ir.async_delete_issue(self._hass, DOMAIN, f"{self._entry.entry_id}_{issue}")  # an ignored one would stay so
            if len(lines) > MAX_LINES:
                lines[MAX_LINES:] = [f"- … (+{len(lines) - MAX_LINES})"]
            ir.async_create_issue(
                self._hass, DOMAIN, f"{self._entry.entry_id}_{issue}", is_fixable=False,
                severity=ir.IssueSeverity.WARNING, translation_key=issue,
                translation_placeholders={"remote": self._entry.title, "entities": "\n".join(lines)},
            )
        self._to_report, self._to_show = set(), set()
