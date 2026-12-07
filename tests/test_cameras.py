"""Remote cameras: local camera entities whose images come from the remote on demand."""
from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

import pytest
from homeassistant.components import camera
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

try:
    from pytest_homeassistant.common import async_fire_time_changed
except ImportError:
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.remote_homeassistant.const import DOMAIN
from custom_components.remote_homeassistant.diagnostics import async_get_config_entry_diagnostics

from .conftest import REMOTE_UUID, connection_state, setup_entry, state_of, wait_for

UNIQUE_ID = f"{REMOTE_UUID[:16]}_camera.garage_porch"
PORCH = {
    "state": "idle",
    "attributes": {
        "friendly_name": "Porch",
        "access_token": "remote-secret",
        "entity_picture": "/api/camera_proxy/camera.porch?token=remote-secret",
        "brand": "Reolink",
        "model_name": "RLC-810A",
        "supported_features": 3,  # on/off and stream
        "frontend_stream_type": "hls",
        "battery": 80,  # added by the camera's integration
    },
}


async def _connected(hass, remote, config_entry):
    remote.states["camera.porch"] = PORCH
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "camera.garage_porch") == "idle")


def _later(hass, minutes):
    """Cameras renew their access token every 5 minutes, which writes their state."""
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=minutes))


async def test_remote_camera_is_a_local_camera(hass, remote, config_entry):
    await _connected(hass, remote, config_entry)

    state = hass.states.get("camera.garage_porch")
    assert state.attributes["friendly_name"] == "Porch"
    assert state.attributes["brand"] == "Reolink"
    assert "remote-secret" not in str(state.attributes)  # the local camera has its own token
    assert state.attributes["entity_picture"].startswith("/api/camera_proxy/camera.garage_porch?token=")
    assert state.attributes["supported_features"] == camera.CameraEntityFeature.ON_OFF  # no stream source
    assert "frontend_stream_type" not in state.attributes  # or the live view would ask for a stream
    assert state.attributes["battery"] == 80  # templates read the camera's own attributes, as on 4.6

    image = await camera.async_get_image(hass, "camera.garage_porch", width=640)
    assert image.content == b"jpeg of camera.porch"
    assert remote.camera_requests[-1].query["width"] == "640"  # resized on the remote: less data on the link
    assert er.async_get(hass).async_get("camera.garage_porch").config_entry_id == config_entry.entry_id
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    assert diagnostics["entities"]["relayed_by_domain"] == {"switch": 1, "camera": 1}


async def test_images_are_fetched_only_when_asked(hass, remote, config_entry):
    await _connected(hass, remote, config_entry)
    await remote.set_state("camera.porch", "recording", **PORCH["attributes"])
    await wait_for(lambda: state_of(hass, "camera.garage_porch") == "recording")
    assert remote.camera_requests == []


async def test_camera_shows_unavailable_during_a_drop(hass, remote, config_entry):
    """Removing its state would leave a ghost that comes back as idle at the next token renewal."""
    await _connected(hass, remote, config_entry)
    remote.available = False
    await remote.drop()
    await wait_for(lambda: connection_state(hass) != "connected")

    assert state_of(hass, "camera.garage_porch") == "unavailable"
    assert state_of(hass, "switch.garage_pump") is None  # plain states still go, as before
    _later(hass, 6)
    await hass.async_block_till_done()
    assert state_of(hass, "camera.garage_porch") == "unavailable"

    remote.available = True
    await wait_for(lambda: state_of(hass, "camera.garage_porch") == "idle")


async def test_camera_removed_on_the_remote_goes_away(hass, remote, config_entry):
    """Like any registered entity no longer provided: unavailable, and removable from the UI."""
    await _connected(hass, remote, config_entry)
    await remote.remove_state("camera.porch")
    await wait_for(lambda: state_of(hass, "camera.garage_porch") == "unavailable")
    assert hass.states.get("camera.garage_porch").attributes.get("restored") is True
    _later(hass, 6)
    await hass.async_block_till_done()
    assert state_of(hass, "camera.garage_porch") == "unavailable"
    assert state_of(hass, "switch.garage_pump") == "on"
    await remote.set_state("camera.porch", "idle", **PORCH["attributes"])  # back on the remote
    await wait_for(lambda: state_of(hass, "camera.garage_porch") == "idle")


async def test_snapshot_stays_local_and_controls_reach_the_remote(hass, remote, config_entry, tmp_path):
    await _connected(hass, remote, config_entry)
    hass.config.allowlist_external_dirs = {str(tmp_path)}

    await hass.services.async_call(
        "camera", "snapshot", {"entity_id": "camera.garage_porch", "filename": str(tmp_path / "porch.jpg")}, blocking=True
    )
    assert (tmp_path / "porch.jpg").read_bytes() == b"jpeg of camera.porch"

    await hass.services.async_call("camera", "turn_off", {"entity_id": "camera.garage_porch"}, blocking=True)
    await wait_for(lambda: remote.service_calls)
    assert [(c["domain"], c["service"], c["service_data"]) for c in remote.service_calls] == [
        ("camera", "turn_off", {"entity_id": "camera.porch"})  # once, and no snapshot written on the remote
    ]


async def test_homeassistant_turn_off_reaches_the_remote_once(hass, remote, config_entry):
    assert await async_setup_component(hass, "homeassistant", {})
    await _connected(hass, remote, config_entry)
    await hass.services.async_call("homeassistant", "turn_off", {"entity_id": "camera.garage_porch"}, blocking=True)
    await wait_for(lambda: remote.service_calls)
    await remote.set_state("switch.pump", "off")  # a round trip: a second call would have arrived by now
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "off")
    assert [(c["domain"], c["service"]) for c in remote.service_calls] == [("camera", "turn_off")]


async def test_local_camera_with_the_same_id_is_left_alone(hass, remote, config_entry, caplog):
    """The relayed camera gets `_2`: commands and drops must not touch the local camera."""
    assert await async_setup_component(hass, "homeassistant", {})
    er.async_get(hass).async_get_or_create("camera", "demo", "local-porch", suggested_object_id="garage_porch")
    hass.states.async_set("camera.garage_porch", "idle", {"friendly_name": "Local"})
    remote.states["camera.porch"] = PORCH
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "camera.garage_porch_2") == "idle")
    assert "camera shown as camera.garage_porch_2, because camera.garage_porch belongs to another entity" in caplog.text

    await hass.services.async_call("homeassistant", "turn_off", {"entity_id": "camera.garage_porch"}, blocking=True)
    await remote.set_state("switch.pump", "off")
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "off")
    assert remote.service_calls == []

    remote.available = False
    await remote.drop()
    await wait_for(lambda: connection_state(hass) != "connected")
    assert state_of(hass, "camera.garage_porch_2") == "unavailable"
    assert state_of(hass, "camera.garage_porch") == "idle"
    remote.available = True
    await wait_for(lambda: state_of(hass, "camera.garage_porch_2") == "idle")


async def test_renamed_camera_keeps_working(hass, remote, config_entry):
    await _connected(hass, remote, config_entry)
    er.async_get(hass).async_update_entity("camera.garage_porch", new_entity_id="camera.front_door")
    await wait_for(lambda: state_of(hass, "camera.front_door") == "idle")

    await remote.set_state("camera.porch", "recording", **PORCH["attributes"])
    await wait_for(lambda: state_of(hass, "camera.front_door") == "recording")
    await hass.services.async_call("camera", "turn_on", {"entity_id": "camera.front_door"}, blocking=True)
    await wait_for(lambda: remote.service_calls)
    assert remote.service_calls[0]["service_data"] == {"entity_id": "camera.porch"}
    assert hass.states.get("camera.garage_porch") is None


async def test_image_failure_leaves_the_link_alone(hass, remote, config_entry):
    await _connected(hass, remote, config_entry)
    remote.camera_status = 500
    with pytest.raises(HomeAssistantError):
        await camera.async_get_image(hass, "camera.garage_porch")
    await remote.set_state("switch.pump", "off")
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "off")


async def test_reload_brings_the_camera_back(hass, remote, config_entry):
    await _connected(hass, remote, config_entry)
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await wait_for(lambda: remote.connection_count == 2 and state_of(hass, "camera.garage_porch") == "idle")


async def test_camera_update_during_a_reload(hass, remote, config_entry, monkeypatch, caplog):
    """Saving the options reloads the entry: an update in between must not leave a camera nobody owns."""
    await _connected(hass, remote, config_entry)
    unload = hass.config_entries.async_forward_entry_unload

    async def unload_then_update(entry, platform):
        unloaded = await unload(entry, platform)
        if platform == "camera":
            await remote.set_state("camera.porch", "recording", **PORCH["attributes"])
            await asyncio.sleep(0.1)
        return unloaded

    monkeypatch.setattr(hass.config_entries, "async_forward_entry_unload", unload_then_update)
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await wait_for(lambda: remote.connection_count == 2)
    await remote.set_state("camera.porch", "idle", **PORCH["attributes"])
    await wait_for(lambda: state_of(hass, "camera.garage_porch") == "idle")
    assert "already exists" not in caplog.text


async def test_viewers_share_one_image_per_interval(hass, remote, config_entry):
    """Two people on the live view, or a card and a live view, do not double the data."""
    await _connected(hass, remote, config_entry)
    porch = config_entry.runtime_data.cameras["camera.porch"]
    assert porch.frame_interval == 1.0

    await camera.async_get_image(hass, "camera.garage_porch")
    await camera.async_get_image(hass, "camera.garage_porch")
    assert len(remote.camera_requests) == 1
    await camera.async_get_image(hass, "camera.garage_porch", width=320)  # another size: its own image
    assert len(remote.camera_requests) == 2

    porch._attr_frame_interval = 0.05
    await asyncio.sleep(0.1)
    await camera.async_get_image(hass, "camera.garage_porch", width=320)
    assert len(remote.camera_requests) == 3  # the live view moves on


async def test_upgrade_keeps_the_camera_entity_id(hass, remote, config_entry):
    """4.6 wrote the state to the plain id, even when its registry entry says `_2`: dashboards use it."""
    registry = er.async_get(hass)
    registry.async_get_or_create("camera", "demo", "local-porch", suggested_object_id="garage_porch")
    porch = registry.async_get_or_create("camera", DOMAIN, UNIQUE_ID, suggested_object_id="garage_porch")
    assert porch.entity_id == "camera.garage_porch_2"
    registry.async_remove("camera.garage_porch")  # the local camera is gone since

    await _connected(hass, remote, config_entry)
    assert hass.states.get("camera.garage_porch_2") is None
    assert registry.async_get("camera.garage_porch").config_entry_id == config_entry.entry_id


async def test_upgrade_keeps_a_camera_the_user_renamed_in_4_7(hass, remote, config_entry):
    await _connected(hass, remote, config_entry)
    er.async_get(hass).async_update_entity("camera.garage_porch", new_entity_id="camera.front_door")
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await wait_for(lambda: remote.connection_count == 2 and state_of(hass, "camera.front_door") == "idle")
    assert hass.states.get("camera.garage_porch") is None


async def test_disabled_camera_removed_on_the_remote(hass, remote, config_entry, caplog):
    er.async_get(hass).async_get_or_create(
        "camera", DOMAIN, UNIQUE_ID, suggested_object_id="garage_porch", disabled_by=er.RegistryEntryDisabler.USER
    )
    await _connected_plain(hass, remote, config_entry, lambda: state_of(hass, "switch.garage_pump") == "on")
    await remote.remove_state("camera.porch")
    await remote.set_state("switch.pump", "off")
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "off")
    await hass.async_block_till_done()
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


async def test_cameras_stay_plain_states_when_the_camera_component_fails(hass, remote, config_entry, monkeypatch):
    """The link and the other entities still work, reload included."""

    async def broken(hass, config):
        raise RuntimeError("camera cannot load")

    monkeypatch.setattr(camera, "async_setup", broken)
    await _connected_plain(hass, remote, config_entry, lambda: state_of(hass, "camera.garage_porch") == "idle")
    assert hass.states.get("camera.garage_porch").attributes["friendly_name"] == "Porch"
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await wait_for(lambda: remote.connection_count == 2 and state_of(hass, "camera.garage_porch") == "idle")


async def _connected_plain(hass, remote, config_entry, ready):
    remote.states["camera.porch"] = PORCH
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(ready)
