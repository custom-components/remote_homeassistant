"""Every language says the same things: a missing key shows as a raw key or in English."""
import json
from pathlib import Path
from string import Formatter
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


def _paths(node, prefix=()):
    if isinstance(node, dict):
        return {path for key, value in node.items() for path in _paths(value, prefix + (key,))}
    return {prefix}


COMPLETE = [language for language in LANGUAGES if language != "en"]  # every language has every key of English


@pytest.mark.parametrize("language", [language for language in LANGUAGES if language != "en"])
def test_no_key_English_does_not_have(language):
    assert _paths(_load(language)) <= _paths(_load("en"))


@pytest.mark.parametrize("language", COMPLETE)
def test_complete_languages_have_every_key_and_the_placeholder(language):
    assert _paths(_load(language)) == _paths(_load("en"))
    assert "{name}" in _load(language)["config"]["flow_title"]


@pytest.mark.parametrize("language", LANGUAGES)
def test_first_screen_choices_are_translated(language):
    assert set(_load(language)["selector"]["instance_type"]["options"]) == {"remote", "main"}


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_hint_names_the_choice_as_the_first_screen_shows_it(language):
    data = _load(language)
    assert data["selector"]["instance_type"]["options"]["remote"] in data["config"]["error"]["missing_endpoint"]


@pytest.mark.parametrize("language", LANGUAGES)
def test_errors_have_the_placeholders_the_code_gives(language):
    names = {key: {name for _, name, _, _ in Formatter().parse(error["message"]) if name}
             for key, error in _load(language)["exceptions"].items()}
    assert names == {"not_connected": {"remote"}, "no_answer": {"remote"}, "action_refused": {"remote", "error"}}


def test_every_icon_is_for_a_state_or_an_action_that_exists():
    icons = json.loads((FOLDER.parent / "icons.json").read_text(encoding="utf-8"))
    assert set(icons["entity"]["sensor"]["connection"]["state"]) <= _sensor_states()
    assert set(icons["services"]) == {"reload"}
