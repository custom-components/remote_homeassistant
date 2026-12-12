"""Which remote entities are relayed: by domain, entity, pattern, label or area."""
from __future__ import annotations

import fnmatch
import re

from homeassistant.core import split_entity_id, valid_entity_id

from .const import (CONF_EXCLUDE_AREAS, CONF_EXCLUDE_DOMAINS, CONF_EXCLUDE_ENTITIES, CONF_EXCLUDE_LABELS,
                    CONF_INCLUDE_AREAS, CONF_INCLUDE_DOMAINS, CONF_INCLUDE_ENTITIES, CONF_INCLUDE_LABELS)

NOWHERE = (frozenset(), None)  # labels and area of an entity the remote's registry does not hold


def is_pattern(value: str) -> bool:
    """Whether a value of an entity list is a shell pattern, such as sensor.*_battery."""
    return any(char in value for char in "*?[")


class _Rules:
    """One side of the filter: what it names, by any of the five criteria."""

    def __init__(self, domains, entities, labels, areas):
        self.domains = set(domains)
        self.entities = {value for value in entities if not is_pattern(value)}  # a set lookup, as before 4.8
        self.globs = sorted(value for value in entities if is_pattern(value))
        self._globs = re.compile("|".join(fnmatch.translate(glob) for glob in self.globs)) if self.globs else None
        self.labels = set(labels)
        self.areas = set(areas)

    def __bool__(self):
        return bool(self.domains or self.entities or self.globs or self.labels or self.areas)

    def placed(self, labels, area) -> bool:
        return not self.labels.isdisjoint(labels) or (area is not None and area in self.areas)

    def names(self, entity_id, labels, area) -> bool:
        return (
            entity_id in self.entities
            or split_entity_id(entity_id)[0] in self.domains
            or (self._globs is not None and self._globs.match(entity_id) is not None)
            or self.placed(labels, area)
        )


class EntityFilter:
    """Excluded entities are never relayed; when anything is included, only what is included is."""

    def __init__(self, options):
        self.include = _Rules(*(options.get(key) or [] for key in (
            CONF_INCLUDE_DOMAINS, CONF_INCLUDE_ENTITIES, CONF_INCLUDE_LABELS, CONF_INCLUDE_AREAS)))
        self.exclude = _Rules(*(options.get(key) or [] for key in (
            CONF_EXCLUDE_DOMAINS, CONF_EXCLUDE_ENTITIES, CONF_EXCLUDE_LABELS, CONF_EXCLUDE_AREAS)))

    @property
    def uses_registry(self) -> bool:
        """Whether labels or areas are used: the remote's registries must then be read."""
        return bool(self.include.labels or self.include.areas or self.exclude.labels or self.exclude.areas)

    def __call__(self, entity_id, labels=frozenset(), area=None) -> bool:
        if self.exclude.names(entity_id, labels, area):
            return False
        return not self.include or self.include.names(entity_id, labels, area)

    def placed(self, placement) -> dict:
        """The entities labels or areas include or exclude: what a change of the remote's registries can change."""
        return {
            entity_id: where for entity_id, where in placement.items()
            if self.include.placed(*where) or self.exclude.placed(*where)
        }

    def remote_filter(self, placement) -> dict:
        """The filter of subscribe_entities: the remote sends what passes it, never less than what is relayed.

        Home Assistant's filter knows no label nor area: they go as the entities that have them.
        With both sides set, only the included part goes; the rest is filtered here.
        """
        side, rules = ("include", self.include) if self.include else ("exclude", self.exclude)
        if not rules:
            return {}
        entities = {entity_id for entity_id in rules.entities if valid_entity_id(entity_id)}  # else refused
        entities.update(entity_id for entity_id, where in placement.items() if rules.placed(*where))
        # shortcut: labels or areas that name no entity yet leave an empty filter, and the remote sends every
        # state (still filtered here); send a filter matching nothing if metered links report it.
        return {side: {"domains": sorted(rules.domains), "entities": sorted(entities), "entity_globs": rules.globs}}


def placement(entities, devices) -> dict:
    """Labels and area of each entity of the remote's registry, those of its device included."""
    by_id = {device["id"]: device for device in devices}
    result = {}
    for entity in entities:
        device = by_id.get(entity.get("di")) or {}
        labels = frozenset(entity.get("lb") or ()) | frozenset(device.get("labels") or ())
        result[entity["ei"]] = (labels, entity.get("ai") or device.get("area_id"))
    return result
