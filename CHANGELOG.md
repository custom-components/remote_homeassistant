# Changelog

What changes in each version, as Home Assistant shows it when updating. Older versions: [GitHub releases](https://github.com/custom-components/remote_homeassistant/releases).

## 4.9

Entities keep the IDs your automations and dashboards use, their settings and their history. The one exception, two remotes that used the same ID, is under "Check before updating".

### New

- **Renaming a relayed entity works.** Its state, its history and the actions follow the new ID (#363).
- **A new entity prefix keeps the settings.** The entities take the new prefix with their name, icon, area, labels and history, instead of being created again next to `unavailable` leftovers. An entity you renamed here keeps its ID.
- **Numbers show as many decimals as on the remote**, instead of all of them (#231). It follows a change made there while the link is up; decimals chosen here, in the settings of the entity, win.
- **An entity renamed on the remote is still the same one here**, with its settings and its history. Its ID follows, unless you renamed it here. It must have a unique ID on the remote, and 4.9 must have connected once before the rename.
- **Prefix and filters when adding a remote.** They are asked before anything is created, so no entity is left under an ID or in a history you did not want (#305).
- **Choose what is relayed by integration** (`mqtt`, `zha`…), under Only or Never: no more long lists of entities (#347). **Hidden entities** of the remote can be left out too, with one switch under Never (#219). Both follow what changes on the remote, without a reload. In YAML: `integrations` under `include` and `exclude`, `hidden: true` under `exclude`. Nothing changes until you use them.
- **Entities are listed under their remote** in Settings → Devices & services (#290).
- **Keep the device and the category of remote entities.** Choose the entities under "Copy device grouping and categories for these remote entities" in the options, or `registry_metadata_entities` in YAML: they are grouped under their device and marked as configuration or diagnostic, as on the remote. Entity IDs do not change. Deselecting an entity puts back what it had. It takes entity IDs only, not patterns such as `sensor.*_battery`. See [configuration](https://github.com/custom-components/remote_homeassistant/blob/master/docs/configuration.md#copy-device-grouping-and-categories).
- **A Connectivity sensor per remote**, on while the link is up and off otherwise, for automations and alerts (#221). The connection sensor, which tells why, stays as it is.
- **Errors in your language.** When a camera control or a proxy action fails because the remote is not connected, does not answer or refuses it, the message is in the language of the interface and names the remote.
- **A copied device the remote no longer has can be deleted** from its page (⋮ → Delete), with its entities.
- The connection sensor has an icon for each state, and the documentation has [examples](https://github.com/custom-components/remote_homeassistant/blob/master/docs/examples.md) and the [known limitations](https://github.com/custom-components/remote_homeassistant/blob/master/docs/how-it-works.md#known-limitations).

### Fixes

- **An action refused to a user here is no longer sent to the remote.** Home Assistant refused it on the main instance, but the remote ran it, with the rights of the link's token. This concerns users limited to reading or to some entities, and the actions reserved to administrators.
- **Proxy actions check who calls them**, see "Check before updating".
- **A remote can no longer act on another one.** With `call_service` or `*` under Subscribed events, an action that ran on a remote was run again on the others, and on itself without a prefix. Automations still see the event.
- **The repairs of a remote can no longer fill the memory of the main instance**: their texts are cut at 10,000 characters, and 200 repairs are shown at most.
- **A name that is not valid text no longer keeps Home Assistant from saving its entities.** The wrong character shows as `?`.
- **`homeassistant.toggle` on a relayed entity works.** The remote received it twice, and the second one undid the first. `homeassistant.turn_on` and `turn_off` are sent once too.
- **No more `_2` lines that stay `unavailable`** next to an entity that works: the entity and its line in the entity registry are one again (#363).
- **Removing a remote removes its entities** from the entity registry (#302). Lines left by remotes removed before stay: remove them in Settings → Devices & services → Entities.
- **A remote added from the interface keeps its options when it is also in `configuration.yaml`.** The YAML replaced them, the entity prefix included, at each start and at each `remote_homeassistant.reload`. It is ignored now, and the log says so: remove it from the file.
- With only labels or areas under Only, and no entity in them yet, the remote sent every state, for nothing. It sends none now.
- Updating from 4.6 with capitals in the entity prefix moved the cameras you had renamed to another ID.
- **Two instances that relay each other no longer multiply their entities.** Each one leaves out its own entities when they come back from the other, cameras included, instead of copying them again and again with one more prefix (#294). An instance relayed through another one still works. The main instance alone needs this version, whatever 4.x the other one runs. Copies made before stay in the entity registry, `unavailable`: remove them in Settings → Devices & services → Entities.

### Check before updating

- **Two remotes with the same entity ID** wrote to it in turn. The one that has it in the entity registry keeps it, the entity of the other gets a new ID such as `sensor.temperature_2`. A repair lists the old and new IDs: update the automations and dashboards that use them. An entity prefix per remote avoids this.
- **Entities you renamed before 4.9** keep the ID their state has always had, not the name you chose, which had no effect. A repair lists them: you can rename them again.
- **A remote added from the interface and also in `configuration.yaml`** now follows the interface only: check its options there if you were changing them in the file.
- **To change the address or the token of a remote, use ⋮ → Reconfigure, never remove it and add it again.** Removing a remote now also removes the names, areas and labels of its entities.
- **Proxy actions of users who are not administrators.** They need the right to control every entity, which ordinary users have. The actions Home Assistant reserves to administrators, such as `homeassistant.restart` or any `reload`, are now refused to them. Administrators and automations are not concerned; a script a user starts runs with the rights of that user.
- **Going back to 4.8** keeps the IDs and the settings, with three exceptions. An entity you renamed in 4.9 is back under its ID without the new name, until you update again. Two remotes that used the same ID write to it in turn again. Filters by integration and hidden entities are ignored: replace them first, and remove these keys from the YAML, which 4.8 refuses. Make a backup before updating, as for any update.

More in [the entity IDs](https://github.com/custom-components/remote_homeassistant/blob/master/docs/how-it-works.md#the-id-of-a-relayed-entity).

### Thanks

- @Wheemer for the devices and categories (#459).

### Behind the scenes

- The integration follows the Gold rules of Home Assistant's quality scale, by our own assessment: [the list](https://github.com/custom-components/remote_homeassistant/blob/master/custom_components/remote_homeassistant/quality_scale.yaml).
- Updates are tested from the entity and device registries that 4.6.1, 4.7.1 and 4.8 really write: entity IDs, names and settings must come through unchanged.

## 4.8.2 - Choose whether to show the remote's repairs

### New

- **The remote's repairs can be turned off.** "Show the remote's repairs", in the first step of the options of each remote. Off, they stay on the remote only. On by default: nothing changes until you turn it off (#478). Not available for remotes set up in YAML.

## 4.8.1 - Repairs no longer loop between two linked instances

Update as soon as you can if two of your instances are linked both ways, each one a remote of the other. Updating one of them stops the loop.

### Fixes

- **Two instances linked both ways no longer copy each other's repairs without end.** With 4.8, one repair on either side was enough: the list grew by several MB in seconds, kept the processor busy, then cut the link. The entity filters did not prevent it.

### Check before updating

- **Remotes in a chain.** An instance shows the repairs of its own remotes only, no longer those its remotes show from theirs.

## 4.8 - A link that heals by itself, and a new token without removing the remote

Only the main instance needs this version. Remote nodes on any 4.x keep working. It also has the fixes of 4.7.1.

### New

- **The remote's repairs show on the main instance**, under Settings → Repairs, prefixed with the remote's name: a remote waiting for a restart after an update no longer goes unnoticed. One that only asks for a confirmation, like that restart, can be fixed from here: you confirm on the main instance and it runs on the remote, which needs an administrator token. The others link to the remote. They disappear once fixed. Any token can list them.
- **Change the address or the token of a remote without removing it**: ⋮ → Reconfigure next to the remote. It must be the same remote; its entities, their IDs and the options are kept (#351, #265, #222). The saved token is not shown; left empty, it is kept.
- **A refused token asks for a new one.** The link stops trying, Home Assistant asks for a new token under Settings → Devices & services, and nothing is removed.
- **Choose what is relayed by label, area or pattern.** The filter screen now has two parts, Only and Never, each taking domains, labels and areas of the remote, entity IDs and patterns such as `sensor.*_battery` (#409). A label changed on the remote applies without a reload. Also in YAML: `labels:` and `areas:` under `include` and `exclude`, patterns in `entities:`. Labels need a remote on Home Assistant 2024.4 or later; an older one says so once in the log.
- **Less data on metered links.** A remote with Home Assistant 2024.9 or later sends only the entities that pass the filter, and only what changes in them (#410, #343). An older remote sends everything, as before.
- **See what the link costs.** Each remote has a "Data received" sensor: the remote's messages and the camera images since the link started, in MB. Its history gives the data per day; the diagnostics split it between messages and images.
- **Fewer camera images on a metered link.** "Seconds between camera images" in the options (or `camera_interval` in YAML): each camera asks the remote for one image at most that often, and the last image is shown again in between.
- **A token without administrator rights is enough** for states, actions, proxy actions and cameras. The documentation explains how to create a dedicated user; events outside the list Home Assistant allows to every user are refused to such a token, and the log says which.
- **Documentation with diagrams**: [how it works](https://github.com/custom-components/remote_homeassistant/blob/master/docs/how-it-works.md), [configuration](https://github.com/custom-components/remote_homeassistant/blob/master/docs/configuration.md) and [choosing what is relayed](https://github.com/custom-components/remote_homeassistant/blob/master/docs/filtering.md), next to the troubleshooting guide. The README is now a short overview.
- The forms, the connection sensor and the repairs are now also in Basque, Simplified Chinese, Traditional Chinese and Turkish.

### Fixes

- **A remote that is switched off no longer delays the start of Home Assistant** (#170, #364, #383, #389).
- **The link always comes back.** A timeout, an unexpected message or an error could end it until the next restart, with the sensor still showing "connected" (#190, #211, #215, #338).
- **No more drops on slow links.** The link is checked after 30 seconds without traffic and closed after 15 seconds without an answer, instead of 5 (#292, #303, #317).
- **Relayed entities stay during an outage**, as `unavailable` with their attributes, instead of being removed and created again (#194, #254, #319, #346).
- Changing the options during an outage no longer leaves a second link, which sent every action twice.
- Memory no longer grows with each message sent to the remote.
- An outage writes one line to the log, at info level, when it starts and one when it ends, instead of an error every 10 seconds. Another Home Assistant answering at the remote's address stays a warning: it needs you.
- An action the remote refuses is written to the log of the main instance. An action called during an outage is written to the log once per outage. A proxy action called during an outage fails at once instead of after 10 seconds.
- `KeyError: 'service_description_cache'` right after a restart.
- Adding a remote by hand or in YAML while Home Assistant shows it under Discovered no longer aborts with `already_in_progress`, and the YAML remote is no longer skipped.
- A remote that refuses to list its actions still relays its states; only the proxy actions are missing, and the log says so.
- A remote that accepts the connection and no longer answers (frozen, half-open link) is retried after 30 seconds, instead of 5 minutes. Adding it, reconfiguring it or reloading the YAML also gives up after 30 seconds, with "Failed to connect to server" (#389).
- With no entity prefix, a remote entity no longer takes over a local entity with the same ID: the local one keeps its state, and the log names the ID once (#435). An entity removed on the remote no longer removes the local one either.
- A new entity on the remote, under a device, label or area that a Never filter leaves out, was relayed for a moment and left an entry in the entity registry (#424). It now waits for its labels and area to be read, about 2 seconds, and is never relayed.
- **Cameras show again for remotes added from Discovered.** Since 4.7.1 their images were refused, with `is larger than the maximum message size of 0 bytes` in the log: those remotes saved a maximum message size of 0, which means no limit for the link. Images are now read up to 16 MB in that case. Nothing to change in the settings.
- An entity prefix with capitals (`Garage_`) left the entities `unavailable` when the remote answered after Home Assistant had started, with `a local entity has that ID` in the log (4.8rc1 to 4.8rc3).
- **An action on a relayed entity only reaches that entity.** An area, device, label or floor targeted in the same action was sent too: a remote with an area of the same ID ran the action on all of it. `recorder` actions, such as purging the history of a relayed entity, are no longer sent to the remote.
- The remote can only fire on the main instance the events listed under Subscribed events.
- The options of a remote set up in YAML open again when one of its filters leaves out a key, such as the unit.

### Check before updating

- **Automations.** During an outage the relayed entities are `unavailable` instead of missing. A trigger on any state change now fires on the drop and on the return (add `not_from: unavailable` and `not_to: unavailable` where that matters); a trigger "to `on`" no longer fires at each reconnection. Templates that test `states('…') == 'unknown'` for a missing entity get `unavailable`.
- **Revoked token.** After a refusal (HTTP 401) the main instance stops trying until you enter a token, where it used to retry every 10 seconds; those retries got it banned by remotes with `ip_ban_enabled`.
- A silent link is now noticed after about 45 seconds instead of 25.
- A new diagnostic sensor, "Data received", appears on each remote's device. It goes back to 0 at each restart.
- The filter screen changed: the saved domains and entities are kept, under Only and Never. An entity typed by hand must be an entity ID or a pattern.
- In the diagnostics, `seen_on_remote` became `sent_by_remote`: with a remote that filters, it counts what the filter lets through, not every entity of the remote.
- Log messages changed: adjust alerts that match the old text (`heartbeat failed`, `Could not connect to …, retry in 10 seconds`). Outages are now info lines: an alert on errors no longer sees them, the connection sensor does.
- An action sent during an outage is not replayed when the link is back: it never was, the log now says so.
- **No prefix and the same ID on both sides?** The local entity now wins and the remote one is not relayed. If you relied on the remote one replacing it, set an entity prefix in the options.

### Thanks

- @olliemaller for leaving local entities alone (#438), and @mdeweerd for reporting it (#435).
- @jokinzengotita for the Basque translation (#451) and @aktastarik for the Turkish translation (#452).
- @Capacitator for the Traditional Chinese translation (#457) and @martinnnni for the Simplified Chinese translation (#462).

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
