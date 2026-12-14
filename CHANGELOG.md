# Changelog

What changes in each version, as Home Assistant shows it when updating. Older versions: [GitHub releases](https://github.com/custom-components/remote_homeassistant/releases).

## 4.7.1 - Certificate check and a size limit on camera images

Two fixes for 4.7. Only the main instance needs this version.

### Fixes

- A remote whose entry has no "Verify SSL" setting now checks the certificate, as the documentation says (#434). Remotes added through the form or in YAML already have the setting and do not change.
- A camera image larger than the link's "Maximum Message Size" (16 MiB by default) is no longer read into memory: the camera shows no image and the log says why (#436).

### New

- The forms and the connection sensor are now also in Arabic.

### Check before updating

- A remote without the "Verify SSL" setting that uses a self-signed certificate will stop connecting. Turn "Verify SSL" off: remove the remote and add it again, or set `verify_ssl: false` in YAML.

### Thanks

- @olliemaller for both fixes (#437, #439), @A-AL-ANAZI for the Arabic translation (#431), and @mdeweerd for reporting #434 and #436.

[All changes since 4.7](https://github.com/custom-components/remote_homeassistant/compare/4.7...4.7.1)

## 4.7 - Remote cameras, diagnostics, and options that save again

The first new version since 4.6.1, tried as three release candidates since 7 December. Remote cameras now work through the link, diagnostics make your issues quicker to solve, and the options can be saved again.

Only the main instance needs this version. Remote nodes on 4.6 keep working; update them as well to see their version in the diagnostics.

### New

- **Remote cameras work on the main instance** (#291, #261). Each remote camera is now a camera entity: its picture and its live view come through the link, so your browser no longer needs to reach the remote. Images are fetched only while someone looks at them. Turn on, turn off and motion detection act on the remote camera. During a drop, the camera shows unavailable.
- **Diagnostics to attach to an issue.** Settings → Devices & services → Remote Home-Assistant → ⋮ → Download diagnostics: versions on both sides, the last 20 link events with their reason, what is relayed. Tokens, addresses, names and prefixes are left out.
- **Clearer connection errors.** They give the reason (HTTP status, a login page answering instead of Home Assistant, another instance answering), and name each remote by a short code such as `remote 4F2K9Q`.
- **Troubleshooting guide** for the common problems, and a guided bug report form: [troubleshooting](https://github.com/custom-components/remote_homeassistant/blob/master/docs/troubleshooting.md).
- **More languages.** The forms and the connection sensor are now also in French, Spanish, Italian, Dutch and Polish, next to English, German, Portuguese and Slovak.

### Fixes

- Imported groups now refer to the prefixed member entities on the main instance (#125). Unexpected member values are preserved without interrupting the link.
- **The options can be saved again** when they hold an entity, a domain or an action the remote no longer has ("… is not a valid option", #362). The lists now also accept a value typed by hand.
- An action typed by hand without its domain (`restart_pump` instead of `script.restart_pump`) is skipped with a warning in the log. It used to stop the states from being relayed.
- Logs no longer show the remote's address, host name or IP addresses. Debug logs no longer contain the relayed states (people's locations) or the data of forwarded actions (alarm codes).
- Integration icons on relayed update entities no longer fail with `403: Forbidden`: the main instance serves them (#425). An icon shipped only by an integration installed on the remote shows the default picture.
- The link to the remote on its device page used https for plain http connections, and the reverse.
- Filters set to `above: 0` or `below: 0` were ignored.
- A filter added to options saved before was neither applied nor saved.
- A remote found on the network asked for a "Maximum Message Size" without offering the default.
- An unexpected error message from the remote no longer stops the link.
- Saving the options or reloading while the remote is down no longer leaves the old link retrying next to the new one.
- The "missing endpoint" error no longer suggests a YAML line Home Assistant refuses.
- The "Remote instance" entry of a remote node can be reloaded and removed without an error.
- "Configure" on a remote that is disabled or failed to load explains why, instead of ending in an error.
- The states of the connection sensor are translated again (English, German, Portuguese, Slovak).

### Check before updating

- `camera.snapshot` now saves the image on the main instance, not on the remote's disk.
- `camera.record` and `camera.play_stream` no longer reach the remote: call them on the remote itself.
- Other actions aimed at a relayed camera, such as `onvif.ptz`, no longer reach the remote either. Add the action under "Remote Services" in the options, then call the prefixed action with the entity ID the camera has on the remote (`camera.porch`, not `camera.garage_porch`).
- Camera images use the link's data, but only while something asks for them: a live view takes one image per second, a picture card on an open dashboard takes one every 10 seconds, and a snapshot, an automation or a notification takes one each time. Nothing is fetched while nobody looks. Each image is the size of the camera's snapshot (often 20 to 300 kB): a live view left open uses 70 MB to 1 GB an hour, a picture card left open 0.2 to 2.6 GB a day. On a metered link (4G), keep camera cards off dashboards that stay open (a wall tablet), or stop relaying the cameras by adding `camera` to "Exclude domains" in the options.
- Cameras keep their entity ID. If a local camera already uses it, the remote one gets `_2` and the log says so.
- The connection sensor is now named after the remote, "Garage Connection", instead of "Remote connection to 192.168.1.10:8123". Its entity ID does not change on an existing install; on a new one it is `sensor.garage_connection` (`sensor.garage_yaml_connection` for a remote set up in YAML, titled "Garage (YAML)").
- Log messages are worded differently: adjust alerts that match the old text.
- Templates reading `hass.data["remote_homeassistant"]` (unusual) no longer find anything there.

### Behind the scenes

- Icon shipped with the integration, category and type declared in the manifest, as HACS and Home Assistant now ask.
- First tier (Bronze) of Home Assistant's integration quality scale, tracked in `quality_scale.yaml`.
- One shutdown listener per link instead of one per reconnection, and a remote whose platforms cannot be unloaded keeps its link working.

### Thanks

- @Harshit-kothari for the fix of imported groups (#427).
- @stats2909, @hax4dazy, @JaybeRF, @mauriluk and @RadekHvizdos for reporting what this version fixes, and everyone who tried the release candidates.

[All changes since 4.6.1](https://github.com/custom-components/remote_homeassistant/compare/4.6.1...4.7)

## 4.7rc3 - Remote cameras, diagnostics, and options that save again

**Release candidate.** You are offered it because you turned on beta versions for this repository. This is what 4.7 will be unless a problem shows up: tell us how it goes, good or bad, [report a bug](https://github.com/custom-components/remote_homeassistant/issues/new/choose) with the diagnostics attached.

Only the main instance needs this version. Remote nodes on 4.6 keep working; update them as well to see their version in the diagnostics.

### New

- **Remote cameras work on the main instance.** Each remote camera is now a camera entity: its picture and its live view come through the link, so your browser no longer needs to reach the remote. Images are fetched only while someone looks at them. Turn on, turn off and motion detection act on the remote camera. During a drop, the camera shows unavailable.
- **Diagnostics to attach to an issue.** Settings → Devices & services → Remote Home-Assistant → ⋮ → Download diagnostics: versions on both sides, the last 20 link events with their reason, what is relayed. Tokens, addresses, names and prefixes are left out.
- **Clearer connection errors.** They give the reason (HTTP status, a login page answering instead of Home Assistant, another instance answering), and name each remote by a short code such as `remote 4F2K9Q`.
- **Troubleshooting guide** for the common problems, and a guided bug report form: [troubleshooting](https://github.com/custom-components/remote_homeassistant/blob/master/docs/troubleshooting.md).
- **More languages.** The forms and the connection sensor are now also in French, Spanish, Italian, Dutch and Polish, next to English, German, Portuguese and Slovak.

### Fixes

- Imported groups now refer to the prefixed member entities on the main instance (#125). Unexpected member values are preserved without interrupting the link.
- **The options can be saved again** when they hold an entity, a domain or an action the remote no longer has ("… is not a valid option", #362). The lists now also accept a value typed by hand.
- An action typed by hand without its domain (`restart_pump` instead of `script.restart_pump`) is skipped with a warning in the log. It used to stop the states from being relayed.
- Logs no longer show the remote's address, host name or IP addresses. Debug logs no longer contain the relayed states (people's locations) or the data of forwarded actions (alarm codes).
- Integration icons on relayed update entities no longer fail with `403: Forbidden`: the main instance serves them (#425). An icon shipped only by an integration installed on the remote shows the default picture.
- The link to the remote on its device page used https for plain http connections, and the reverse.
- Filters set to `above: 0` or `below: 0` were ignored.
- A filter added to options saved before was neither applied nor saved.
- A remote found on the network asked for a "Maximum Message Size" without offering the default.
- An unexpected error message from the remote no longer stops the link.
- Saving the options or reloading while the remote is down no longer leaves the old link retrying next to the new one.
- The "missing endpoint" error no longer suggests a YAML line Home Assistant refuses.
- The "Remote instance" entry of a remote node can be reloaded and removed without an error.
- "Configure" on a remote that is disabled or failed to load explains why, instead of ending in an error.
- The states of the connection sensor are translated again (English, German, Portuguese, Slovak).

### Check before updating

- `camera.snapshot` now saves the image on the main instance, not on the remote's disk.
- `camera.record` and `camera.play_stream` no longer reach the remote: call them on the remote itself.
- Other actions aimed at a relayed camera, such as `onvif.ptz`, no longer reach the remote either. Add the action under "Remote Services" in the options, then call the prefixed action with the entity ID the camera has on the remote (`camera.porch`, not `camera.garage_porch`).
- Camera images use the link's data, but only while something asks for them: a live view takes one image per second, a picture card on an open dashboard takes one every 10 seconds, and a snapshot, an automation or a notification takes one each time. Nothing is fetched while nobody looks. Each image is the size of the camera's snapshot (often 20 to 300 kB): a live view left open uses 70 MB to 1 GB an hour, a picture card left open 0.2 to 2.6 GB a day. On a metered link (4G), keep camera cards off dashboards that stay open (a wall tablet), or stop relaying the cameras by adding `camera` to "Exclude domains" in the options.
- Cameras keep their entity ID. If a local camera already uses it, the remote one gets `_2` and the log says so.
- The connection sensor is now named after the remote, "Garage Connection", instead of "Remote connection to 192.168.1.10:8123". Its entity ID does not change on an existing install; on a new one it is `sensor.garage_connection` (`sensor.garage_yaml_connection` for a remote set up in YAML, titled "Garage (YAML)").
- Log messages are worded differently: adjust alerts that match the old text.
- Templates reading `hass.data["remote_homeassistant"]` (unusual) no longer find anything there.

### Behind the scenes

- Icon shipped with the integration, category and type declared in the manifest, as HACS and Home Assistant now ask.
- First tier (Bronze) of Home Assistant's integration quality scale, tracked in `quality_scale.yaml`.
- One shutdown listener per link instead of one per reconnection, and a remote whose platforms cannot be unloaded keeps its link working.

[All changes since 4.6.1](https://github.com/custom-components/remote_homeassistant/compare/4.6.1...4.7rc3)

## 4.7rc2 - Remote cameras, diagnostics, and options that save again

**Release candidate.** You are offered it because you turned on beta versions for this repository. This is what 4.7 will be unless a problem shows up: tell us how it goes, good or bad, [report a bug](https://github.com/custom-components/remote_homeassistant/issues/new/choose) with the diagnostics attached.

Only the main instance needs this version. Remote nodes on 4.6 keep working; update them as well to see their version in the diagnostics.

### New

- **Remote cameras work on the main instance.** Each remote camera is now a camera entity: its picture and its live view come through the link, so your browser no longer needs to reach the remote. Images are fetched only while someone looks at them. Turn on, turn off and motion detection act on the remote camera. During a drop, the camera shows unavailable.
- **Diagnostics to attach to an issue.** Settings → Devices & services → Remote Home-Assistant → ⋮ → Download diagnostics: versions on both sides, the last 20 link events with their reason, what is relayed. Tokens, addresses, names and prefixes are left out.
- **Clearer connection errors.** They give the reason (HTTP status, a login page answering instead of Home Assistant, another instance answering), and name each remote by a short code such as `remote 4F2K9Q`.
- **Troubleshooting guide** for the common problems, and a guided bug report form: [troubleshooting](https://github.com/custom-components/remote_homeassistant/blob/master/docs/troubleshooting.md).
- **More languages.** The forms and the connection sensor are now also in French, Spanish, Italian, Dutch and Polish, next to English, German, Portuguese and Slovak.

### Fixes

- **The options can be saved again** when they hold an entity, a domain or an action the remote no longer has ("… is not a valid option", #362). The lists now also accept a value typed by hand.
- An action typed by hand without its domain (`restart_pump` instead of `script.restart_pump`) is skipped with a warning in the log. It used to stop the states from being relayed.
- Logs no longer show the remote's address, host name or IP addresses. Debug logs no longer contain the relayed states (people's locations) or the data of forwarded actions (alarm codes).
- Integration icons on relayed update entities no longer fail with `403: Forbidden`: the main instance serves them (#425). An icon shipped only by an integration installed on the remote shows the default picture.
- The link to the remote on its device page used https for plain http connections, and the reverse.
- Filters set to `above: 0` or `below: 0` were ignored.
- A filter added to options saved before was neither applied nor saved.
- A remote found on the network asked for a "Maximum Message Size" without offering the default.
- An unexpected error message from the remote no longer stops the link.
- Saving the options or reloading while the remote is down no longer leaves the old link retrying next to the new one.
- The "missing endpoint" error no longer suggests a YAML line Home Assistant refuses.
- The "Remote instance" entry of a remote node can be reloaded and removed without an error.
- "Configure" on a remote that is disabled or failed to load explains why, instead of ending in an error.
- The states of the connection sensor are translated again (English, German, Portuguese, Slovak).

### Check before updating

- `camera.snapshot` now saves the image on the main instance, not on the remote's disk.
- `camera.record` and `camera.play_stream` no longer reach the remote: call them on the remote itself.
- Other actions aimed at a relayed camera, such as `onvif.ptz`, no longer reach the remote either. Add the action under "Remote Services" in the options, then call the prefixed action with the entity ID the camera has on the remote (`camera.porch`, not `camera.garage_porch`).
- Camera images use the link's data, but only while something asks for them: a live view takes one image per second, a picture card on an open dashboard takes one every 10 seconds, and a snapshot, an automation or a notification takes one each time. Nothing is fetched while nobody looks. Each image is the size of the camera's snapshot (often 20 to 300 kB): a live view left open uses 70 MB to 1 GB an hour, a picture card left open 0.2 to 2.6 GB a day. On a metered link (4G), keep camera cards off dashboards that stay open (a wall tablet), or stop relaying the cameras by adding `camera` to "Exclude domains" in the options.
- Cameras keep their entity ID. If a local camera already uses it, the remote one gets `_2` and the log says so.
- The connection sensor is now named after the remote, "Garage Connection", instead of "Remote connection to 192.168.1.10:8123". Its entity ID does not change on an existing install; on a new one it is `sensor.garage_connection` (`sensor.garage_yaml_connection` for a remote set up in YAML, titled "Garage (YAML)").
- Log messages are worded differently: adjust alerts that match the old text.
- Templates reading `hass.data["remote_homeassistant"]` (unusual) no longer find anything there.

### Behind the scenes

- Icon shipped with the integration, category and type declared in the manifest, as HACS and Home Assistant now ask.
- First tier (Bronze) of Home Assistant's integration quality scale, tracked in `quality_scale.yaml`.
- One shutdown listener per link instead of one per reconnection, and a remote whose platforms cannot be unloaded keeps its link working.

[All changes since 4.6.1](https://github.com/custom-components/remote_homeassistant/compare/4.6.1...4.7rc2)

## 4.7rc1 - Remote cameras, diagnostics, and options that save again

**Release candidate.** You are offered it because you turned on beta versions for this repository. This is what 4.7 will be unless a problem shows up: tell us how it goes, good or bad, [report a bug](https://github.com/custom-components/remote_homeassistant/issues/new/choose) with the diagnostics attached.

Only the main instance needs this version. Remote nodes on 4.6 keep working; update them as well to see their version in the diagnostics.

### New

- **Remote cameras work on the main instance.** Each remote camera is now a camera entity: its picture and its live view come through the link, so your browser no longer needs to reach the remote. Images are fetched only while someone looks at them. Turn on, turn off and motion detection act on the remote camera. During a drop, the camera shows unavailable.
- **Diagnostics to attach to an issue.** Settings → Devices & services → Remote Home-Assistant → ⋮ → Download diagnostics: versions on both sides, the last 20 link events with their reason, what is relayed. Tokens, addresses, names and prefixes are left out.
- **Clearer connection errors.** They give the reason (HTTP status, a login page answering instead of Home Assistant, another instance answering), and name each remote by a short code such as `remote 4F2K9Q`.
- **Troubleshooting guide** for the common problems, and a guided bug report form: [troubleshooting](https://github.com/custom-components/remote_homeassistant/blob/master/docs/troubleshooting.md).
- **More languages.** The forms and the connection sensor are now also in French, Spanish, Italian, Dutch and Polish, next to English, German, Portuguese and Slovak.

### Fixes

- **The options can be saved again** when they hold an entity, a domain or an action the remote no longer has ("… is not a valid option", #362). The lists now also accept a value typed by hand.
- An action typed by hand without its domain (`restart_pump` instead of `script.restart_pump`) is skipped with a warning in the log. It used to stop the states from being relayed.
- Logs no longer show the remote's address, host name or IP addresses. Debug logs no longer contain the relayed states (people's locations) or the data of forwarded actions (alarm codes).
- The link to the remote on its device page used https for plain http connections, and the reverse.
- Filters set to `above: 0` or `below: 0` were ignored.
- A filter added to options saved before was neither applied nor saved.
- A remote found on the network asked for a "Maximum Message Size" without offering the default.
- An unexpected error message from the remote no longer stops the link.
- Saving the options or reloading while the remote is down no longer leaves the old link retrying next to the new one.
- The "missing endpoint" error no longer suggests a YAML line Home Assistant refuses.
- The "Remote instance" entry of a remote node can be reloaded and removed without an error.
- "Configure" on a remote that is disabled or failed to load explains why, instead of ending in an error.
- The states of the connection sensor are translated again (English, German, Portuguese, Slovak).

### Check before updating

- `camera.snapshot` now saves the image on the main instance, not on the remote's disk.
- `camera.record` and `camera.play_stream` no longer reach the remote: call them on the remote itself.
- Other actions aimed at a relayed camera, such as `onvif.ptz`, no longer reach the remote either. Add the action under "Remote Services" in the options, then call the prefixed action with the entity ID the camera has on the remote (`camera.porch`, not `camera.garage_porch`).
- Camera images use the link's data, but only while something asks for them: a live view takes one image per second, a picture card on an open dashboard takes one every 10 seconds, and a snapshot, an automation or a notification takes one each time. Nothing is fetched while nobody looks. Each image is the size of the camera's snapshot (often 20 to 300 kB): a live view left open uses 70 MB to 1 GB an hour, a picture card left open 0.2 to 2.6 GB a day. On a metered link (4G), keep camera cards off dashboards that stay open (a wall tablet), or stop relaying the cameras by adding `camera` to "Exclude domains" in the options.
- Cameras keep their entity ID. If a local camera already uses it, the remote one gets `_2` and the log says so.
- The connection sensor is now named after the remote, "Garage Connection", instead of "Remote connection to 192.168.1.10:8123". Its entity ID does not change on an existing install; on a new one it is `sensor.garage_connection` (`sensor.garage_yaml_connection` for a remote set up in YAML, titled "Garage (YAML)").
- Log messages are worded differently: adjust alerts that match the old text.
- Templates reading `hass.data["remote_homeassistant"]` (unusual) no longer find anything there.

### Behind the scenes

- Icon shipped with the integration, category and type declared in the manifest, as HACS and Home Assistant now ask.
- First tier (Bronze) of Home Assistant's integration quality scale, tracked in `quality_scale.yaml`.
- One shutdown listener per link instead of one per reconnection, and a remote whose platforms cannot be unloaded keeps its link working.

[All changes since 4.6.1](https://github.com/custom-components/remote_homeassistant/compare/4.6.1...4.7rc1)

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
