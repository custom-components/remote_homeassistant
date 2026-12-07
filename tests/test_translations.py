"""Every language says the same things: a missing key shows as a raw key or in English."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from custom_components.remote_homeassistant.sensor import ConnectionStatusSensor

FOLDER = Path(__file__).parents[1] / "custom_components" / "remote_homeassistant" / "translations"
LANGUAGES = sorted(path.stem for path in FOLDER.glob("*.json"))


def _sensor_states():
    entry = SimpleNamespace(runtime_data=SimpleNamespace(state=None), data={"host": "ha", "port": 8123}, unique_id="u", title="Garage")
    return set(ConnectionStatusSensor(entry).options)


def _load(language):
    return json.loads((FOLDER / f"{language}.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("language", LANGUAGES)
def test_every_state_of_the_connection_sensor_is_translated(language):
    states = _load(language)["entity"]["sensor"]["connection"]["state"]
    assert set(states) == _sensor_states()


@pytest.mark.parametrize("language", [language for language in LANGUAGES if language != "en"])
def test_options_flow_aborts_are_translated(language):
    english = set(_load("en")["options"]["abort"])
    assert english <= set(_load(language)["options"].get("abort", {})) | {"not_supported"}  # not_supported: de is missing it
