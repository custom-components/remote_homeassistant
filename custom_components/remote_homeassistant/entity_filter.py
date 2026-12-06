"""Entity ID matching for include and exclude lists."""
from __future__ import annotations

import fnmatch
import re

_GLOB_CHARS = frozenset("*?[")


def is_entity_pattern(entity_id: str) -> bool:
    """Return whether an entity ID contains a glob pattern."""
    return any(char in entity_id for char in _GLOB_CHARS)


class EntityMatcher:
    """Match exact entity IDs through a set and globs through one regex."""

    def __init__(self, entity_ids=()) -> None:
        self.exact = set()
        patterns = []

        for entity_id in entity_ids:
            if is_entity_pattern(entity_id):
                patterns.append(fnmatch.translate(entity_id))
            else:
                self.exact.add(entity_id)

        self._pattern = re.compile("|".join(patterns)) if patterns else None

    def matches(self, entity_id: str) -> bool:
        """Return whether the entity ID is in the configured set or matches a glob."""
        return entity_id in self.exact or (
            self._pattern is not None and self._pattern.match(entity_id) is not None
        )

    def __bool__(self) -> bool:
        return bool(self.exact) or self._pattern is not None
