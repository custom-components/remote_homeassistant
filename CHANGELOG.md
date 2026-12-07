# Changelog

What changes in each version, as Home Assistant shows it when updating. Older versions: [GitHub releases](https://github.com/custom-components/remote_homeassistant/releases).

## 4.7 - Remote cameras, diagnostics, and options that save again

Only the main instance needs this version. Remote nodes on 4.6 keep working; update them as well to see their version in the diagnostics.

Already on 4.7b1? Since then: the options form saves again, an action typed without its domain no longer stops the relay, the remote node entry reloads, cameras keep the attributes of their own (battery, last motion…), the diagnostics list the entities left behind and can be downloaded for a disabled entry, and the connection sensor has a new name and translated states.

### New

- **Remote cameras work on the main instance.** Each remote camera is now a camera entity: its picture and its live view come through the link, so your browser no longer needs to reach the remote. Images are fetched only while someone looks at them. Turn on, turn off and motion detection act on the remote camera. During a drop, the camera shows unavailable.
- **Diagnostics to attach to an issue.** Settings → Devices & services → Remote Home-Assistant → ⋮ → Download diagnostics: versions on both sides, the last 20 link events with their reason, what is relayed. Tokens, addresses, names and prefixes are left out.
- **Clearer connection errors.** They give the reason (HTTP status, a login page answering instead of Home Assistant, another instance answering), and name each remote by a short code such as `remote 4F2K9Q`.
- **Troubleshooting guide** for the common problems, and a guided bug report form: [troubleshooting](https://github.com/custom-components/remote_homeassistant/blob/master/docs/troubleshooting.md).

### Fixes

- **The options can be saved again** when they hold an entity, a domain or an action the remote no longer has ("… is not a valid option", #362). The lists now also accept a value typed by hand.
- An action typed by hand without its domain (`restart_pump` instead of `script.restart_pump`) is skipped with a warning in the log. It used to stop the states from being relayed.
- Logs no longer show the remote's address or IP addresses. Debug logs no longer contain the relayed states (people's locations) or the data of forwarded actions (alarm codes).
- The link to the remote on its device page used https for plain http connections, and the reverse.
- Filters set to `above: 0` or `below: 0` were ignored.
- An unexpected error message from the remote no longer stops the link.
- The "missing endpoint" error no longer suggests a YAML line Home Assistant refuses.
- The "Remote instance" entry of a remote node can be reloaded and removed without an error.
- The states of the connection sensor are translated again (English, German, Portuguese, Slovak).

### Check before updating

- `camera.snapshot` now saves the image on the main instance, not on the remote's disk.
- `camera.record` and `camera.play_stream` no longer reach the remote: call them on the remote itself.
- Other actions aimed at a relayed camera, such as `onvif.ptz`, no longer reach the remote either. Add the action under "Remote Services" in the options, then call the prefixed action with the entity ID the camera has on the remote (`camera.porch`, not `camera.garage_porch`).
- A live view shows one image per second, each the size of the camera's snapshot (often 20 to 300 kB). Left open on a metered link (4G), it uses data the whole time; a picture card refreshes every 10 seconds instead.
- Cameras keep their entity ID. If a local camera already uses it, the remote one gets `_2` and the log says so.
- The connection sensor is now named after the remote, "Garage Connection", instead of "Remote connection to 192.168.1.10:8123". Its entity ID does not change on an existing install; on a new one it is `sensor.garage_connection`.
- Log messages are worded differently: adjust alerts that match the old text.
- Templates reading `hass.data["remote_homeassistant"]` (unusual) no longer find anything there.

### Behind the scenes

- Icon shipped with the integration, category and type declared in the manifest, as HACS and Home Assistant now ask.
- First tier (Bronze) of Home Assistant's integration quality scale, tracked in `quality_scale.yaml`.

[All changes since 4.6.1](https://github.com/custom-components/remote_homeassistant/compare/4.6.1...4.7)

## 4.7b1 - Remote cameras and diagnostics

**Beta.** You are offered it because you turned on beta versions for this repository. Tell us how it goes, good or bad: [report a bug](https://github.com/custom-components/remote_homeassistant/issues/new/choose) with the diagnostics attached.

Only the main instance needs this version. Remote nodes on 4.6 keep working; update them as well to see their version in the diagnostics.

### New

- **Remote cameras work on the main instance.** Each remote camera is now a camera entity: its picture and its live view come through the link, so your browser no longer needs to reach the remote. Images are fetched only while someone looks at them. Turn on, turn off and motion detection act on the remote camera. During a drop, the camera shows unavailable.
- **Diagnostics to attach to an issue.** Settings → Devices & services → Remote Home-Assistant → ⋮ → Download diagnostics: versions on both sides, the last 20 link events with their reason, what is relayed. Tokens, addresses, names and prefixes are left out.
- **Clearer connection errors.** They give the reason (HTTP status, a login page answering instead of Home Assistant, another instance answering), and name each remote by a short code such as `remote 4F2K9Q`.
- **Troubleshooting guide** for the common problems, and a guided bug report form: [troubleshooting](https://github.com/custom-components/remote_homeassistant/blob/master/docs/troubleshooting.md).

### Fixes

- Logs no longer show the remote's address or IP addresses. Debug logs no longer contain the relayed states (people's locations) or the data of forwarded actions (alarm codes).
- The link to the remote on its device page used https for plain http connections, and the reverse.
- Filters set to `above: 0` or `below: 0` were ignored.
- An unexpected error message from the remote no longer stops the link.
- The "missing endpoint" error no longer suggests a YAML line Home Assistant refuses.

### Check before updating

- `camera.snapshot` now saves the image on the main instance, not on the remote's disk.
- `camera.record` and `camera.play_stream` no longer reach the remote: call them on the remote itself.
- A live view shows one image per second, each the size of the camera's snapshot (often 20 to 300 kB). Left open on a metered link (4G), it uses data the whole time; a picture card refreshes every 10 seconds instead.
- Log messages are worded differently: adjust alerts that match the old text.
- Cameras keep their entity ID. If a local camera already uses it, the remote one gets `_2` and the log says so.

[All changes since 4.6.1](https://github.com/custom-components/remote_homeassistant/compare/4.6.1...4.7b1)
