"""YAML validation and matching for include/exclude entity filters."""
from __future__ import annotations

import pytest
import voluptuous as vol

from custom_components.remote_homeassistant import INSTANCES_SCHEMA
from custom_components.remote_homeassistant.entity_filter import EntityMatcher


def _validate(include_entities=None, exclude_entities=None):
    instance = {"host": "remote.example", "access_token": "token"}
    if include_entities is not None:
        instance["include"] = {"entities": include_entities}
    if exclude_entities is not None:
        instance["exclude"] = {"entities": exclude_entities}
    return INSTANCES_SCHEMA(instance)


def test_yaml_entity_patterns_keep_exact_id_handling():
    config = _validate(
        include_entities="LIGHT.DESK, sensor.*_BATTERY",
        exclude_entities=["SWITCH.PUMP", "binary_sensor.[ab]*"],
    )

    assert config["include"]["entities"] == [
        "light.desk",
        "sensor.*_battery",
    ]
    assert config["exclude"]["entities"] == [
        "switch.pump",
        "binary_sensor.[ab]*",
    ]


def test_yaml_entity_patterns_reject_invalid_exact_ids():
    with pytest.raises(vol.Invalid, match="invalid entity ID"):
        _validate(include_entities=["sensor.*_battery", "not an entity"])


def test_entity_matcher_uses_exact_ids_and_globs():
    matcher = EntityMatcher(["light.desk", "sensor.*_battery", "switch.[fp]an"])

    assert matcher.matches("light.desk")
    assert matcher.matches("sensor.hall_battery")
    assert matcher.matches("switch.fan")
    assert matcher.matches("switch.pan")
    assert not matcher.matches("light.porch")
    assert not matcher.matches("sensor.temperature")
    assert not matcher.matches("switch.van")
    assert not EntityMatcher().matches("light.desk")
    assert not EntityMatcher()
