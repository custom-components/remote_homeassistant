"""Which remote entities are relayed: by domain, integration, entity, pattern, label, area, or because hidden."""
from __future__ import annotations

import fnmatch
import re
from typing import NamedTuple

from homeassistant.core import split_entity_id, valid_entity_id

from .const import (CONF_EXCLUDE_AREAS, CONF_EXCLUDE_DOMAINS, CONF_EXCLUDE_ENTITIES, CONF_EXCLUDE_HIDDEN,
                    CONF_EXCLUDE_INTEGRATIONS, CONF_EXCLUDE_LABELS, CONF_INCLUDE_AREAS, CONF_INCLUDE_DOMAINS,
                    CONF_INCLUDE_ENTITIES, CONF_INCLUDE_INTEGRATIONS, CONF_INCLUDE_LABELS)


class Placed(NamedTuple):
    """What the remote's registry tells of an entity. The default: it does not hold it."""

    labels: frozenset = frozenset()
    area: str | None = None
    integration: str | None = None
    hidden: bool = False


NOWHERE = Placed()


def is_pattern(value: str) -> bool:
    """Whether a value of an entity list is a shell pattern, such as sensor.*_battery."""
    return any(char in value for char in "*?[")


class _Rules:
    """One side of the filter: what it names, by any of the criteria."""

    def __init__(self, domains, entities, labels, areas, integrations, hidden=False):
        self.domains = set(domains)
        self.entities = {value for value in entities if not is_pattern(value)}  # a set lookup, as before 4.8
        self.globs = sorted(value for value in entities if is_pattern(value))
        self._globs = re.compile("|".join(fnmatch.translate(glob) for glob in self.globs)) if self.globs else None
        self.labels = set(labels)
        self.areas = set(areas)
        self.integrations = {value.strip().lower() for value in integrations}  # free text in the forms
        self.hidden = hidden

    def __bool__(self):
        return bool(self.domains or self.entities or self.globs or self.uses_registry)

    @property
    def uses_registry(self) -> bool:
        return bool(self.labels or self.areas or self.integrations or self.hidden)

    def placed(self, where) -> bool:
        return (
            not self.labels.isdisjoint(where.labels)
            or where.area in self.areas
            or where.integration in self.integrations
            or (self.hidden and where.hidden)
        )

    def names(self, entity_id, where) -> bool:
        return (
            entity_id in self.entities
            or split_entity_id(entity_id)[0] in self.domains
            or (self._globs is not None and self._globs.match(entity_id) is not None)
            or self.placed(where)
        )


class EntityFilter:
    """Excluded entities are never relayed; when anything is included, only what is included is."""

    def __init__(self, options):
        self.include = _Rules(*(options.get(key) or [] for key in (
            CONF_INCLUDE_DOMAINS, CONF_INCLUDE_ENTITIES, CONF_INCLUDE_LABELS, CONF_INCLUDE_AREAS,
            CONF_INCLUDE_INTEGRATIONS)))
        self.exclude = _Rules(*(options.get(key) or [] for key in (
            CONF_EXCLUDE_DOMAINS, CONF_EXCLUDE_ENTITIES, CONF_EXCLUDE_LABELS, CONF_EXCLUDE_AREAS,
            CONF_EXCLUDE_INTEGRATIONS)), hidden=bool(options.get(CONF_EXCLUDE_HIDDEN)))

    @property
    def uses_registry(self) -> bool:
        """Whether what only the remote's registries tell is used: they must then be read."""
        return self.include.uses_registry or self.exclude.uses_registry

    def __call__(self, entity_id, where=NOWHERE) -> bool:
        if self.exclude.names(entity_id, where):
            return False
        return not self.include or self.include.names(entity_id, where)

    def placed(self, placement) -> dict:
        """The entities the registries include or exclude: what a change there can change."""
        return {
            entity_id: where for entity_id, where in placement.items()
            if self.include.placed(where) or self.exclude.placed(where)
        }

    def remote_filter(self, placement) -> dict:
        """The filter of subscribe_entities: the remote sends what passes it, never less than what is relayed.

        Home Assistant's filter knows entity IDs and domains only: the rest goes as the entities that have it.
        With both sides set, only the included part goes; the rest is filtered here.
        """
        side, rules = ("include", self.include) if self.include else ("exclude", self.exclude)
        if not rules:
            return {}
        entities = {entity_id for entity_id in rules.entities if valid_entity_id(entity_id)}  # else refused
        entities.update(entity_id for entity_id, where in placement.items() if rules.placed(where))
        # shortcut: labels, areas or integrations that name no entity yet leave an empty filter, and the remote sends
        # every state (still filtered here); send a filter matching nothing if metered links report it.
        return {side: {"domains": sorted(rules.domains), "entities": sorted(entities), "entity_globs": rules.globs}}


def placement(entities, devices) -> dict:
    """Where each entity of the remote's registry is, the labels and the area of its device included."""
    by_id = {device["id"]: device for device in devices}
    result = {}
    for entity in entities:
        device = by_id.get(entity.get("di")) or {}
        labels = frozenset(entity.get("lb") or ()) | frozenset(device.get("labels") or ())
        result[entity["ei"]] = Placed(
            labels, entity.get("ai") or device.get("area_id"), entity.get("pl"), bool(entity.get("hb")))
    return result
