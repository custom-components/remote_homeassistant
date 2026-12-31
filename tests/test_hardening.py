"""What a local user, or the remote itself, must not get through the link."""
from __future__ import annotations

import json

import pytest
from homeassistant.auth.const import GROUP_ID_READ_ONLY, GROUP_ID_USER
from homeassistant.core import Context
from homeassistant.exceptions import Unauthorized, UnknownUser
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

try:
    from pytest_homeassistant.common import MockUser, async_mock_service
except ImportError:
    from pytest_homeassistant_custom_component.common import MockUser, async_mock_service
try:
    from homeassistant.helpers.json import prepare_save_json
except ImportError:  # older Home Assistant
    from homeassistant.helpers.json import json_bytes as prepare_save_json

from custom_components.remote_homeassistant.const import DOMAIN
from custom_components.remote_homeassistant.rest_api import loads

from .conftest import setup_entry, wait_for


async def _connected(hass, remote, config_entry, **options):
    remote.states["lock.front"] = {"state": "locked", "attributes": {}}
    remote.states["light.desk"] = {"state": "off", "attributes": {}}
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, **options})
    await setup_entry(hass, config_entry)
    await wait_for(lambda: hass.states.get("light.garage_desk") is not None)


async def _as(hass, group):
    """The context of a user of this group."""
    user = MockUser(groups=[await hass.auth.async_get_group(group)]).add_to_hass(hass)
    return Context(user_id=user.id)


async def _nothing_was_sent(hass, remote):
    """A round trip: anything sent before it has arrived."""
    await remote.set_state("light.desk", "on")
    await wait_for(lambda: hass.states.get("light.garage_desk").state == "on")
    await hass.async_block_till_done()
    assert remote.service_calls == []


async def test_an_action_refused_here_is_not_sent(hass, remote, config_entry):
    """Home Assistant fires call_service before it checks the user."""
    assert await async_setup_component(hass, "lock", {})
    await _connected(hass, remote, config_entry)

    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            "lock", "unlock", {"entity_id": "lock.garage_front"}, blocking=True,
            context=await _as(hass, GROUP_ID_READ_ONLY),
        )
    with pytest.raises(UnknownUser):
        await hass.services.async_call(
            "lock", "unlock", {"entity_id": "lock.garage_front"}, blocking=True, context=Context(user_id="gone"),
        )
    await _nothing_was_sent(hass, remote)


async def test_a_user_limited_to_some_entities(hass, remote, config_entry):
    async_mock_service(hass, "light", "turn_on")
    async_mock_service(hass, "lock", "unlock")
    await _connected(hass, remote, config_entry)
    user = MockUser(groups=[]).add_to_hass(hass)
    user.mock_policy({"entities": {"entity_ids": {"light.garage_desk": True}}})

    await hass.services.async_call(
        "lock", "unlock", {"entity_id": ["lock.garage_front", "light.garage_desk"]}, blocking=True,
        context=Context(user_id=user.id),
    )
    await _nothing_was_sent(hass, remote)
    await hass.services.async_call(
        "light", "turn_on", {"entity_id": "light.garage_desk"}, blocking=True, context=Context(user_id=user.id)
    )
    await wait_for(lambda: remote.service_calls)


@pytest.mark.parametrize("who", ["automation", "user", "administrator"])
async def test_who_may_act_still_does(hass, remote, config_entry, hass_admin_user, who):
    async_mock_service(hass, "lock", "unlock")
    await _connected(hass, remote, config_entry, services=["script.pump"])
    context = {"automation": Context(), "administrator": Context(user_id=hass_admin_user.id)}.get(who)
    context = context or await _as(hass, GROUP_ID_USER)

    await hass.services.async_call("lock", "unlock", {"entity_id": "lock.garage_front"}, blocking=True, context=context)
    await wait_for(lambda: remote.service_calls)
    await hass.services.async_call("script", "garage_pump", {}, blocking=True, context=context)
    assert [call["service"] for call in remote.service_calls] == ["unlock", "pump"]


async def test_actions_home_assistant_keeps_for_administrators(hass, remote, config_entry, hass_admin_user):
    """Read from the real registration: this fails if a new Home Assistant writes it another way."""
    assert await async_setup_component(hass, "homeassistant", {})
    await _connected(hass, remote, config_entry, services=["homeassistant.restart", "hassio.host_reboot", "mqtt.reload"])
    user = await _as(hass, GROUP_ID_USER)

    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            "homeassistant", "reload_config_entry", {"entity_id": "light.garage_desk"}, blocking=True, context=user
        )
    for domain, service in (("homeassistant", "restart"), ("hassio", "host_reboot"), ("mqtt", "reload")):
        with pytest.raises(Unauthorized):
            await hass.services.async_call(domain, f"garage_{service}", {}, blocking=True, context=user)
    await _nothing_was_sent(hass, remote)

    await hass.services.async_call(
        "homeassistant", "garage_restart", {}, blocking=True, context=Context(user_id=hass_admin_user.id)
    )
    assert remote.service_calls[0]["service"] == "restart"


async def test_entity_actions_kept_for_administrators(hass, remote, config_entry):
    """Such as update.install since Home Assistant 2026: open to every user before, and so it is here."""
    assert await async_setup_component(hass, "update", {})
    remote.states["update.core"] = {"state": "on", "attributes": {"supported_features": 1}}
    await _connected(hass, remote, config_entry)
    try:
        await hass.services.async_call(
            "update", "install", {"entity_id": "update.garage_core"}, blocking=True, context=await _as(hass, GROUP_ID_USER)
        )
    except Unauthorized:
        await _nothing_was_sent(hass, remote)
    else:
        await wait_for(lambda: remote.service_calls)


async def test_proxy_action_of_a_read_only_user(hass, remote, config_entry):
    await _connected(hass, remote, config_entry, services=["script.pump"])
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            "script", "garage_pump", {}, blocking=True, context=await _as(hass, GROUP_ID_READ_ONLY)
        )
    await _nothing_was_sent(hass, remote)


async def test_an_action_of_the_remote_is_not_sent_back(hass, remote, config_entry):
    """call_service under Subscribed events: automations see it, no remote runs it."""
    seen = []
    hass.bus.async_listen("call_service", lambda event: seen.append(event.data["service"]))
    await _connected(hass, remote, config_entry, subscribe_events=["call_service"])

    await remote.push_event(
        {"domain": "lock", "service": "unlock", "service_data": {"entity_id": "lock.garage_front"}}, "call_service"
    )
    await wait_for(lambda: "unlock" in seen)
    await _nothing_was_sent(hass, remote)


async def _repair(hass, remote, config_entry, text, placeholders, count=1):
    remote.issues = [
        {"domain": "demo", "issue_id": str(n), "translation_key": "k", "severity": "warning", "is_fixable": False,
         "ignored": False, "translation_placeholders": placeholders} for n in range(count)
    ]
    remote.issue_texts = {"component.demo.issues.k.title": text}
    await setup_entry(hass, config_entry)

    def shown():
        return [issue for (domain, _), issue in ir.async_get(hass).issues.items() if domain == DOMAIN]
    await wait_for(shown)
    return shown()


@pytest.mark.parametrize(("text", "placeholders"), [
    ("{p0}", {f"p{n}": f"{{p{n + 1}}}" * 2 for n in range(16)} | {"p16": "x" * 8}),  # each one holds the next one twice
    ("{p}" * 5000, {"p": ["x" * 5000]}),  # one long value, many times
], ids=["nested", "repeated"])
async def test_the_text_of_a_repair_stays_short(hass, remote, config_entry, text, placeholders):
    (issue,) = await _repair(hass, remote, config_entry, text, placeholders)
    assert len(issue.translation_placeholders["title"]) <= 10_000


async def test_placeholders_of_a_repair(hass, remote, config_entry):
    (issue,) = await _repair(hass, remote, config_entry, "{a} {b} {unknown}", {"a": "{b}", "b": 5})
    assert issue.translation_placeholders["title"] == "{b} 5 {unknown}"


async def test_the_number_of_repairs_is_bounded(hass, remote, config_entry, caplog):
    assert len(await _repair(hass, remote, config_entry, "t", {}, count=250)) == 200
    assert "only the first 200" in caplog.text


async def test_a_name_that_is_not_text_does_not_block_the_registry(hass, remote, config_entry):
    """A lone surrogate, which Home Assistant cannot write: nothing of the entity registry was saved any more."""
    await _connected(hass, remote, config_entry)
    await remote.set_state("sensor.odd", "1", friendly_name="Pump \ud800")
    await wait_for(lambda: hass.states.get("sensor.garage_odd") is not None)

    assert "Pump ?" in hass.states.get("sensor.garage_odd").name
    prepare_save_json(er.async_get(hass)._data_to_save())
    prepare_save_json([state.as_dict() for state in hass.states.async_all()])


@pytest.mark.parametrize(("sent", "read"), [
    ('{"a": 1, "é": "\\ud83d\\ude00"}', {"a": 1, "é": "\U0001f600"}),
    ('{"a": NaN, "b": [-Infinity, "NaN"]}', {"a": None, "b": [None, "NaN"]}),  # sent by a remote before 2022
    ('{"\\udfff": "\\ud800 \\u00e9", "n": 123456789012345678901234567890}', {"?": "? é", "n": 1.2345678901234568e29}),
])
def test_only_what_home_assistant_can_write_is_read(sent, read):
    assert loads(sent) == read
    prepare_save_json(loads(sent))


def test_what_is_not_json_is_still_refused():
    with pytest.raises(ValueError):
        loads("<html>")
    json.dumps(loads("[]"))
