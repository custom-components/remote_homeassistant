"""Remote cameras: local camera entities whose images come from the remote on demand."""
from __future__ import annotations

import asyncio
import importlib.abc
import logging
import sys
import time
from datetime import timedelta

import aiohttp
import pytest
from homeassistant.components import camera
from homeassistant.components.camera import Camera
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_values import EntityValues
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

try:
    from pytest_homeassistant.common import async_fire_time_changed
except ImportError:
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.remote_homeassistant import connection as link_module
from custom_components.remote_homeassistant import DATA_CUSTOMIZE
from custom_components.remote_homeassistant.camera import RemoteCamera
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
    await wait_for(lambda: state_of(hass, "camera.garage_porch") == "idle" and connection_state(hass) == "connected")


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


async def test_image_keeps_the_remote_content_type(hass, remote, config_entry):
    await _connected(hass, remote, config_entry)
    remote.camera_content_type = "image/png"
    assert (await camera.async_get_image(hass, "camera.garage_porch")).content_type == "image/png"


async def test_images_are_fetched_only_when_asked(hass, remote, config_entry):
    await _connected(hass, remote, config_entry)
    await remote.set_state("camera.porch", "recording", **PORCH["attributes"])
    await wait_for(lambda: state_of(hass, "camera.garage_porch") == "recording")
    assert remote.camera_requests == []


async def test_nothing_is_fetched_while_nobody_looks(hass, remote, config_entry):
    """Metered links: no image goes over the link on its own, not at set-up, not on token renewals, not on reconnection."""
    await _connected(hass, remote, config_entry)
    for _ in range(3):
        _later(hass, 6)  # the camera renews its access token every 5 minutes, and writes its state
        await hass.async_block_till_done()
    await remote.drop()
    await wait_for(lambda: remote.connection_count == 2)
    await wait_for(lambda: connection_state(hass) == "connected")
    await remote.set_state("camera.porch", "recording", **PORCH["attributes"])
    await wait_for(lambda: state_of(hass, "camera.garage_porch") == "recording")
    assert remote.camera_requests == []


async def test_excluding_the_camera_domain_stops_the_cameras(hass, remote, config_entry):
    """The way out for a metered link, as the changelog says: no camera, no image."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, "exclude_domains": ["camera"]})
    remote.states["camera.porch"] = PORCH
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "switch.garage_pump") == "on")
    assert hass.states.get("camera.garage_porch") is None
    assert config_entry.runtime_data.cameras == {}
    assert remote.camera_requests == []


async def test_camera_shows_unavailable_during_a_drop(hass, remote, config_entry):
    """Removing its state would leave a ghost that comes back as idle at the next token renewal."""
    await _connected(hass, remote, config_entry)
    remote.available = False
    await remote.drop()
    await wait_for(lambda: connection_state(hass) != "connected")

    assert state_of(hass, "camera.garage_porch") == "unavailable"
    assert state_of(hass, "switch.garage_pump") == "unavailable"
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


async def test_camera_removed_on_the_remote_during_a_drop_goes_away(hass, remote, config_entry):
    await _connected(hass, remote, config_entry)
    remote.available = False
    await remote.drop()
    await wait_for(lambda: state_of(hass, "camera.garage_porch") == "unavailable")
    del remote.states["camera.porch"]
    remote.available = True
    await wait_for(lambda: hass.states.get("camera.garage_porch").attributes.get("restored") is True)
    assert config_entry.runtime_data.cameras == {}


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


async def test_camera_control_refused_by_the_remote(hass, remote, config_entry, caplog):
    await _connected(hass, remote, config_entry)
    caplog.set_level(logging.DEBUG, logger="custom_components.remote_homeassistant")
    remote.refuse_calls = "Camera is locked by its privacy shutter"
    with pytest.raises(HomeAssistantError, match="privacy shutter"):
        await hass.services.async_call("camera", "turn_off", {"entity_id": "camera.garage_porch"}, blocking=True)
    assert "refused: Camera is locked by its privacy shutter" in caplog.text  # forwarded calls leave this trace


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


@pytest.mark.parametrize("attributes", [{"friendly_name": "Porch"}, {}], ids=["customized", "no name"])
async def test_camera_updates_leave_the_registry_alone(hass, remote, config_entry, attributes):
    """Past 100 registry writes in an hour, Home Assistant asks users to report a bug."""
    hass.data[DATA_CUSTOMIZE] = EntityValues(exact={"camera.garage_porch": {"friendly_name": "Front porch"}})
    remote.states["camera.porch"] = {"state": "idle", "attributes": attributes}
    await setup_entry(hass, config_entry)
    await wait_for(lambda: state_of(hass, "camera.garage_porch") == "idle")
    await hass.async_block_till_done()
    updates = []
    hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, updates.append)
    for state in ("recording", "idle", "recording"):
        await remote.set_state("camera.porch", state, **attributes)
    await wait_for(lambda: state_of(hass, "camera.garage_porch") == "recording")
    await hass.async_block_till_done()
    assert updates == []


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


async def test_one_failed_image_does_not_end_the_live_view(hass, remote, config_entry):
    """Home Assistant ends the live view at the first empty image, and the browser does not reopen it."""
    await _connected(hass, remote, config_entry)
    config_entry.runtime_data.cameras["camera.porch"]._attr_frame_interval = 0.05
    await camera.async_get_image(hass, "camera.garage_porch")
    remote.camera_status = 500
    await asyncio.sleep(0.1)
    assert (await camera.async_get_image(hass, "camera.garage_porch")).content == b"jpeg of camera.porch"
    assert len(remote.camera_requests) == 2  # asked again, and the last image served meanwhile


async def test_reload_brings_the_camera_back(hass, remote, config_entry):
    await _connected(hass, remote, config_entry)
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await wait_for(lambda: remote.connection_count == 2 and state_of(hass, "camera.garage_porch") == "idle")


async def test_camera_update_during_a_reload(hass, remote, config_entry, monkeypatch, caplog):
    """Saving the options reloads the entry: an update in between must not leave a camera nobody owns."""
    await _connected(hass, remote, config_entry)
    unload = hass.config_entries.async_forward_entry_unload
    stopped = config_entry.runtime_data

    async def unload_then_update(entry, platform):
        unloaded = await unload(entry, platform)
        if platform == "camera":  # a message the stopped link had already received
            stopped._entities_changed({"c": {"camera.porch": {"+": {"s": "recording"}}}}, first=False)
            await hass.async_block_till_done()
        return unloaded

    monkeypatch.setattr(hass.config_entries, "async_forward_entry_unload", unload_then_update)
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await wait_for(lambda: remote.connection_count == 2)
    await remote.set_state("camera.porch", "idle", **PORCH["attributes"])
    await wait_for(lambda: state_of(hass, "camera.garage_porch") == "idle")
    assert "already exists" not in caplog.text
    assert "does not generate unique IDs" not in caplog.text
    assert config_entry.runtime_data.cameras["camera.porch"].hass is not None


async def test_reload_during_an_outage_leaves_the_camera_to_the_new_link(hass, remote, config_entry, caplog):
    """The stopped link used to come back too and take the camera: refused for good on the new one."""
    remote.available = False
    remote.states["camera.porch"] = PORCH
    await setup_entry(hass, config_entry)
    await wait_for(lambda: remote.discovery_count >= 2)
    assert await hass.config_entries.async_reload(config_entry.entry_id)  # options saved during the outage

    remote.available = True
    await wait_for(lambda: state_of(hass, "camera.garage_porch") == "idle")
    await asyncio.sleep(0.3)  # the old loop retried every 0.05 s
    assert remote.connection_count == 1
    assert config_entry.runtime_data.cameras["camera.porch"].entity_id == "camera.garage_porch"
    assert "does not generate unique IDs" not in caplog.text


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


async def test_longer_interval_set_to_save_data(hass, remote, config_entry):
    """On 4G, the user asks for fewer images: until then, the last one is shown again, whatever its size."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, "camera_interval": 60})
    await _connected(hass, remote, config_entry)
    porch = config_entry.runtime_data.cameras["camera.porch"]
    porch._attr_frame_interval = 0.05  # the live view asks again and again

    await camera.async_get_image(hass, "camera.garage_porch")
    await asyncio.sleep(0.1)
    image = await camera.async_get_image(hass, "camera.garage_porch", width=320)
    assert image.content == b"jpeg of camera.porch"
    assert len(remote.camera_requests) == 1

    porch._last_image = (None, time.monotonic() - 61, b"old")  # the interval has passed
    await camera.async_get_image(hass, "camera.garage_porch")
    assert len(remote.camera_requests) == 2


async def test_live_view_gets_one_image_per_interval(hass, remote, config_entry):
    """Home Assistant asks again one interval after its last request, not after the image arrived."""
    await _connected(hass, remote, config_entry)
    porch = config_entry.runtime_data.cameras["camera.porch"]
    porch._attr_frame_interval = 0.3
    remote.camera_delay = 0.1
    for _ in range(3):
        asked = time.monotonic()
        await camera.async_get_image(hass, "camera.garage_porch")
        await asyncio.sleep(asked + porch.frame_interval - time.monotonic())
    assert len(remote.camera_requests) == 3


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


async def test_upgrade_takes_the_camera_id_back_from_an_older_registration(hass, remote, config_entry):
    """The remote was reinstalled once (new instance ID): its old camera holds the plain ID 4.6 wrote to."""
    registry = er.async_get(hass)
    registry.async_get_or_create("camera", DOMAIN, "fedcba9876543210_camera.garage_porch", suggested_object_id="garage_porch")
    assert registry.async_get_or_create("camera", DOMAIN, UNIQUE_ID, suggested_object_id="garage_porch").entity_id == "camera.garage_porch_2"

    await _connected(hass, remote, config_entry)
    assert registry.async_get("camera.garage_porch").unique_id == UNIQUE_ID
    assert registry.async_get("camera.garage_porch_2").unique_id == "fedcba9876543210_camera.garage_porch"  # not deleted


async def test_upgrade_keeps_a_camera_the_user_renamed_in_4_7(hass, remote, config_entry):
    await _connected(hass, remote, config_entry)
    er.async_get(hass).async_update_entity("camera.garage_porch", new_entity_id="camera.front_door")
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await wait_for(lambda: remote.connection_count == 2 and state_of(hass, "camera.front_door") == "idle")
    assert hass.states.get("camera.garage_porch") is None


async def test_diagnostics_count_only_cameras_with_a_state(hass, remote, config_entry):
    config_entry.add_to_hass(hass)
    er.async_get(hass).async_get_or_create(
        "camera", DOMAIN, UNIQUE_ID, suggested_object_id="garage_porch", disabled_by=er.RegistryEntryDisabler.USER,
        config_entry=config_entry,  # else from 4.6, that showed it all the same
    )
    await _connected_plain(hass, remote, config_entry, lambda: state_of(hass, "switch.garage_pump") == "on")
    link = config_entry.runtime_data
    # Refused by Home Assistant (its unique ID was taken): never added, no entity ID.
    link.cameras["camera.yard"] = RemoteCamera(link, "camera.yard", "taken")
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    assert diagnostics["entities"]["relayed_by_domain"] == {"switch": 1}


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


async def test_cameras_stay_plain_states_when_the_camera_component_fails(hass, remote, config_entry, monkeypatch, caplog):
    """The link and the other entities still work, reload included."""

    async def broken(hass, config):
        raise RuntimeError("camera cannot load")

    monkeypatch.setattr(camera, "async_setup", broken)
    await _connected_plain(hass, remote, config_entry, lambda: state_of(hass, "camera.garage_porch") == "idle")
    assert hass.states.get("camera.garage_porch").attributes["friendly_name"] == "Porch"
    assert "remote cameras stay plain states, the camera component cannot load" in caplog.text  # not only on ImportError
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await wait_for(lambda: remote.connection_count == 2 and state_of(hass, "camera.garage_porch") == "idle")


class _NoNumpy(importlib.abc.MetaPathFinder):
    """A core-only install lacks numpy, which Home Assistant's camera imports."""

    def find_spec(self, name, path, target=None):
        if name == "homeassistant.components.camera":
            raise ModuleNotFoundError("No module named 'numpy'", name="numpy")


async def test_link_works_when_the_camera_component_cannot_be_imported(hass, remote, config_entry, caplog):
    camera_modules = ("homeassistant.components.camera", "homeassistant.components.stream", f"custom_components.{DOMAIN}.camera")
    saved = {name: sys.modules.pop(name) for name in list(sys.modules) if name.startswith(camera_modules)}
    sys.meta_path.insert(0, blocker := _NoNumpy())
    try:
        await _connected_plain(hass, remote, config_entry, lambda: state_of(hass, "camera.garage_porch") == "idle")
        assert state_of(hass, "switch.garage_pump") == "on"
        assert "remote cameras stay plain states, the camera component cannot load" in caplog.text
        assert await hass.config_entries.async_unload(config_entry.entry_id)
    finally:
        sys.meta_path.remove(blocker)
        for name in [name for name in sys.modules if name.startswith(camera_modules)]:
            del sys.modules[name]
        sys.modules.update(saved)


async def _connected_plain(hass, remote, config_entry, ready):
    remote.states["camera.porch"] = PORCH
    remote.states["switch.pump"] = {"state": "on", "attributes": {}}
    await setup_entry(hass, config_entry)
    await wait_for(ready)


async def test_camera_control_with_no_link_fails_at_once(hass, remote, config_entry, monkeypatch):
    """No answer can come: the user sees a refusal now, not a bare timeout after SERVICE_CALL_LIMIT."""
    await _connected(hass, remote, config_entry)
    link = config_entry.runtime_data

    class Dropped:
        closed = False  # not seen yet

        async def send_json(self, data):
            raise aiohttp.ClientConnectionResetError("Cannot write to closing transport")

    for connection in (Dropped(), None):  # the link dropped just now, and there is none
        monkeypatch.setattr(link, "_connection", connection)
        async with asyncio.timeout(2):  # SERVICE_CALL_LIMIT is 10 s
            with pytest.raises(HomeAssistantError, match="not connected"):
                await link.async_call_service("camera", "turn_off", "camera.porch")
    monkeypatch.undo()  # the fixtures unload the entry for real


async def test_camera_control_the_remote_never_answers(hass, remote, config_entry, monkeypatch):
    await _connected(hass, remote, config_entry)
    monkeypatch.setattr(link_module, "SERVICE_CALL_LIMIT", 0.2)
    remote.answer_calls = False
    with pytest.raises(HomeAssistantError, match="did not answer"):
        await hass.services.async_call("camera", "turn_off", {"entity_id": "camera.garage_porch"}, blocking=True)


@pytest.mark.parametrize("content_type", ["text/html", "application/json"])
async def test_an_answer_that_is_no_image_is_not_served_as_one(hass, remote, config_entry, content_type):
    """A tunnel or a login page answering 200 must not set the type of every later frame."""
    await _connected(hass, remote, config_entry)
    assert (await camera.async_get_image(hass, "camera.garage_porch")).content_type == "image/jpeg"
    entity = config_entry.runtime_data.cameras["camera.porch"]
    entity._last_image = (None, 0.0, None)  # past the interval shared by viewers
    remote.camera_content_type = content_type
    with pytest.raises(HomeAssistantError):
        await camera.async_get_image(hass, "camera.garage_porch")
    assert entity.content_type == "image/jpeg"


async def test_camera_removed_on_the_remote_while_it_is_being_added_does_not_come_back(hass, remote, config_entry, monkeypatch):
    """A burst on connect: removed while Home Assistant still adds it, the add used to register an orphan."""
    await _connected(hass, remote, config_entry)
    link = config_entry.runtime_data
    added = Camera.async_added_to_hass

    async def slow(self):
        await asyncio.sleep(0.05)  # what the stream and WebRTC set-up of a real camera takes
        await added(self)

    monkeypatch.setattr(Camera, "async_added_to_hass", slow)
    link._update_camera("camera.yard", f"{REMOTE_UUID[:16]}_camera.garage_yard", "idle", {"friendly_name": "Yard"})
    await asyncio.sleep(0.01)  # the add has started
    link.cameras.pop("camera.yard").async_remote_removed()  # what the removal event does
    await hass.async_block_till_done()

    assert "camera.yard" not in link.cameras
    assert state_of(hass, "camera.garage_yard") in (None, "unavailable")
    assert state_of(hass, "camera.garage_porch") == "idle"
    monkeypatch.undo()  # the fixtures unload the entry for real


async def test_an_image_larger_than_the_maximum_message_size_is_not_read(hass, remote, config_entry, caplog):
    """#436: the body of an answer is bounded like a websocket message."""
    await _connected(hass, remote, config_entry)
    config_entry.runtime_data._max_msg_size = 8  # smaller than "jpeg of camera.porch"
    with pytest.raises(HomeAssistantError):
        await camera.async_get_image(hass, "camera.garage_porch")
    assert "is larger than the maximum message size of 8 bytes" in caplog.text


async def test_an_entry_saved_with_a_maximum_message_size_of_0_still_shows_images(hass, remote, config_entry, caplog):
    """0 is "no limit" for the websocket, and what entries added from discovery before 4.8 hold: images are read."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, data={**config_entry.data, "max_message_size": 0})
    await _connected(hass, remote, config_entry)
    assert (await camera.async_get_image(hass, "camera.garage_porch")).content == b"jpeg of camera.porch"
    assert "maximum message size" not in caplog.text
