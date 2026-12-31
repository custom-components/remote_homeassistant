# Troubleshooting

Find your symptom below: each entry says what you see, why, and what to do.
Still stuck? Open a [bug report](https://github.com/custom-components/remote_homeassistant/issues/new?template=bug_report.yml) and attach the diagnostics file.

- [Collect information](#collect-information)
- The link does not connect:
  [Invalid credentials](#invalid-credentials) ·
  [Missing endpoint](#remote-home-assistant-is-not-loaded-on-this-host) ·
  [Failed to connect](#failed-to-connect-to-server) ·
  [Only one remote connects](#only-one-of-two-remotes-connects) ·
  [Instance id not matching](#instance-id-not-matching) ·
  [Message too big](#websocket-connection-had-an-error-message-too-big)
- The link is unstable:
  [Slow startup](#home-assistant-takes-about-5-minutes-to-start-when-a-remote-is-offline) ·
  [Frequent drops](#the-link-drops-often-or-heartbeat-failed) ·
  [Frozen states](#states-stop-updating-while-the-link-shows-connected) ·
  [Data usage](#the-link-uses-a-lot-of-mobile-data)
- Entities:
  [Only 1 or 2 entities](#the-integration-page-shows-only-1-or-2-entities) ·
  [Entities vanish on a drop](#entities-disappear-when-the-link-drops) ·
  [`_2` duplicates](#duplicate-entities-ending-in-_2) ·
  [IDs after the update to 4.9](#an-entity-id-changed-after-the-update-to-49-or-a-rename-was-undone) ·
  [Cannot delete or edit](#this-entity-does-not-have-a-unique-id-or-you-can-only-delete-0-of-the-1-entities) ·
  [Endless prefixes](#thousands-of-entities-with-repeated-prefixes)
- [Options do not save](#is-not-a-valid-option-when-saving-the-options)
- Actions:
  [Action not found](#action-not-found-on-a-relayed-entity) ·
  [Actions without entity](#actions-that-do-not-target-an-entity) ·
  [service_description_cache](#keyerror-service_description_cache) ·
  [Action did nothing](#an-action-did-nothing-on-the-remote)
- [Cameras and pictures](#cameras-show-no-image-pictures-are-blank)

## Collect information

**Diagnostics file (4.7 and later).** On the main instance: Settings → Devices & services → Remote Home-Assistant →
⋮ next to the remote → Download diagnostics. It shows the versions on both sides, the kind of address in use (private
IP, Tailscale, host name…), the last 20 link events with their reason, your filters and options, and entities
registered under another ID or no longer relayed, and those whose ID the update to 4.9 changed. Tokens, host names, IP addresses, the instance ID, the remote's name
and your prefixes are left out. Home Assistant offers it while
the entry is loaded, connected or not: enable a disabled one first.

**Logs.** Settings → System → Logs, search for `remote_homeassistant`. For more detail: on the integration page,
⋮ → Enable debug logging, reproduce the problem, then ⋮ → Disable debug logging: Home Assistant downloads the log file.

> [!WARNING]
> Before 4.7, debug logs hold every relayed state (people's locations included), the data of forwarded actions
> (alarm codes included) and the remote's address. Do not post them in public: share only the lines a maintainer asks
> for. From 4.7, log lines name the remote by a short code (`remote 4F2K9Q`, also shown as `log_name` in the
> diagnostics) and leave out addresses, names and state contents.

## The link does not connect

### Invalid credentials

**You see:** `Invalid credentials` when adding the remote. From 4.8, a remote that refuses its token shows
`auth_invalid` on the connection sensor and Home Assistant asks for a new token under Settings → Devices & services;
the main instance stops trying, so that the remote does not ban it. Before 4.8: `failed to fetch instance info` with
`InvalidAuth` every 10 seconds. On the remote, `Login attempt or request with invalid authentication from …
Requested URL: '/api/remote_homeassistant/discovery'`.

**Why:** the remote refused the request. Every refusal (HTTP 4xx) except 404 shows as invalid credentials, so the
token is not always the cause. From 4.7 the diagnostics history shows the HTTP code (`InvalidAuth: HTTP 401`).

- **401, token:** the token is wrong, revoked, or was copied with a space. On the remote, create a new token (your
  profile → Security → Long-lived access tokens). From 4.8, paste it where Home Assistant asks for it, or ⋮ next to the
  remote → Reconfigure: entities and options are kept. Before 4.8, remove the remote on the main instance and add it
  again. Relayed entities keep their IDs. Older Home Assistant versions (2024.12 for one) do not restore the ID of an entity
  removed with its entry: there, the connection sensor of an install upgraded from 4.6 comes back as
  `sensor.garage_connection`, and a camera you renamed under its default ID. Check the automations that use them.
- **401, local-only user:** the token's user has "Can only log in from the local network" turned on, and the main
  instance connects from elsewhere (VPN, internet). Use a user without this restriction.
- **403, banned IP:** after failed attempts, a remote with `ip_ban_enabled` in its `http:` configuration bans the main
  instance (`Banned IP … for too many login attempts` in its log). Remove that IP from `ip_bans.yaml` on the remote and
  restart it. A proxy or a Cloudflare rule can also answer 403.
- **400:** "Secure" does not match the port, for example a proxy's HTTPS port reached without "Secure".

### "Remote Home-Assistant is not loaded on this host…"

**You see:** this message when adding the remote (before 4.7: "You need to install Remote Home Assistant on this
host…"), or `EndpointMissing` in the logs.

**Why:** the address does not answer on `/api/remote_homeassistant/discovery`: the integration is missing or not
loaded on the remote, the address points to another instance (the main one itself, for example), or a proxy does not
forward `/api/`.

**Fix:** install the integration on the remote too, then load it in one of two ways, and restart the remote:
- Settings → Devices & services → Add integration → Remote Home-Assistant → **Setup as remote node**;
- or in its `configuration.yaml` (both lines are needed: `remote_homeassistant:` alone is refused):
  ```yaml
  remote_homeassistant:
    instances:
  ```

### "Failed to connect to server"

**You see:** `Failed to connect to server` when adding the remote, or `Could not connect to …, retry in 10 seconds` in
the logs.

**Why:** nothing answers at this address and port, or the answer is not what a Home Assistant websocket sends.

**Check, in this order:**
1. **Host:** a name or an IP address only: no `http://`, no port, no path.
2. **Port:** 8123 by default; 443 behind a reverse proxy, a Cloudflare Tunnel or a Nabu Casa address. Port 0 no longer
   works since Home Assistant 2024.11.3: use 443.
3. **Secure:** on when the remote is reached over HTTPS (its own certificate, a proxy, Nabu Casa). With a self-signed
   certificate, or one that does not match the host name, also turn off "Verify SSL".
4. **Reverse proxy** (nginx, Nginx Proxy Manager, Caddy, Apache): it must pass websockets on `/api/websocket`. In Nginx
   Proxy Manager, turn on "Websockets Support"; in nginx, add
   `proxy_set_header Upgrade $http_upgrade;` and `proxy_set_header Connection "upgrade";`.
5. **Reachability:** from a computer on the main instance's network, open `http(s)://host:port/` in a browser.

### Only one of two remotes connects

**You see:** `Already configured` when adding the second remote, or only the last YAML instance connects.

**Why:** both remotes have the same instance ID, because one was copied from the other (configuration folder, backup,
cloned SD card). The integration tells remotes apart by this ID.

**Fix:** on the copied remote, delete `.storage/core.uuid` and restart it: Home Assistant creates a new ID. Then add it.

### "instance id not matching"

**Why:** another Home Assistant now answers at this address (its IP changed, or it was reinstalled). The integration
stays disconnected rather than mix up two instances.

**Fix:** give the remote a fixed address. If it was reinstalled, remove it on the main instance and add it again.

### "websocket connection had an error" (message too big)

**You see:** `websocket connection had an error`, then `please consider increasing message size with max_message_size`.

**Why:** at each connection the remote sends all its states in one message. From 4.8 with a remote on Home Assistant
2024.9 or later, only those your filters keep; before, all of them. On large installations this message exceeds the
limit (16 MB by default, 4 MB in old versions).

**Fix:** with a remote on 2024.9 or later, relay less (Only, Never). Otherwise, in YAML, set `max_message_size: 33554432` (32 MB). With the UI, ⋮ next to the remote → Reconfigure, and
enter a larger value: entities and options are kept.

If the log also says `devices and categories are no longer copied until a reload`, the link closed twice in a row while it was reading what "Copy device grouping and categories" needs. That copy stops so that the link can stay up. The message that was too large can be another one.

## The link is unstable

### Home Assistant takes about 5 minutes to start when a remote is offline

**You see:** `Setup timed out for bootstrap waiting on … remote_homeassistant …` or `Something is blocking Home
Assistant from wrapping up the start up phase`.

**Why:** before 4.8 ([#383](https://github.com/custom-components/remote_homeassistant/issues/383)), startup waited
for the connection, which retries until the remote answers. Home Assistant moves on after its own timeout.

**Fix:** update to 4.8: the link connects in the background. Before, if a remote will stay offline, disable its entry
(⋮ → Disable).

### The link drops often, or "heartbeat failed"

**Why:** before 4.8, the main instance pinged the remote every 20 seconds and closed the link when no answer came
within 5 seconds. On 4G, Wi-Fi bridges or busy VPNs this happens; the link then reconnects by itself, and relayed
entities disappear meanwhile ([see below](#entities-disappear-when-the-link-drops)). From 4.8 the ping goes out after
30 seconds without traffic and waits 15 seconds for the answer: a dead link is seen within 45 seconds, a slow one is
kept. The diagnostics count the drops (`heartbeat_timeout`, `disconnected`) and the history lists each with its reason.

**Fix:** update to 4.8. From 4.8 an outage writes one line at info level when it starts and one when the link is
back. Before, if the drops are short and only the messages bother you, hide the warnings:
```yaml
logger:
  logs:
    custom_components.remote_homeassistant: error
```

### States stop updating while the link shows connected

**Why:** before 4.8, one message the integration could not handle, or a connection attempt that timed out, stopped the
link for good ([#215](https://github.com/custom-components/remote_homeassistant/issues/215)). From 4.8 such a
message is skipped (`message_ignored` in the diagnostics) and every failure is retried.

**Fix:** update to 4.8. Before, reload the entry (⋮ → Reload), then open a bug report with the diagnostics file, downloaded before the reload
if you can.

### The link uses a lot of mobile data

**Why:** before 4.8, or with a remote older than Home Assistant 2024.9, the remote sends every state change and the
filters only decide what the main instance shows: chatty sensors (power, signal, uptime) cost data even when excluded.

**Fix:** update the main instance to 4.8 and the remote to Home Assistant 2024.9 or later: the remote then sends only
what passes the filter, and only what changed. Exclude chatty sensors (Never → `sensor.*_power`, `sensor.*_signal`),
or list only what you need under Only. `filtered_by_remote: true` in the diagnostics confirms it.

From 4.8, the **Data received** sensor of each remote shows what the link brings in, and the diagnostics split it
between messages and camera images. If the images weigh most, set "Seconds between camera images" in the options.
More in [Data usage](filtering.md#data-usage-on-a-metered-link).

## Entities

### The integration page shows only 1 or 2 entities

Before 4.9, those are the link's own sensors: connection, and from 4.8 data received. Relayed entities are not attached
to the entry: find them in Settings → Devices & services → Entities, filtered on Remote Home-Assistant or searched by their prefix. From 4.9,
every relayed entity is listed under its remote.

### Entities disappear when the link drops

**Why:** before 4.8, on a drop, every relayed entity is removed, then created again when the link comes back.
Triggers on `unavailable` never fire, and other state triggers can fire when the entities come back. From 4.8 they
stay, `unavailable` with their attributes, and come back to their state when the link is up again; only those removed
on the remote meanwhile go away.

**Fix:** with 4.8, a trigger without `from`/`to` (any change) now fires on the drop (to `unavailable`) and on the
return: add `not_from: unavailable` and `not_to: unavailable` where that matters. Before 4.8, in automations that use relayed entities, add a condition on the connection sensor being `connected`. To be
alerted of a drop, trigger on the Connectivity sensor being off for a few minutes (from 4.9), or on the connection sensor leaving `connected`. The states of the latter are `connecting`, `connected`,
`reconnecting`, `disconnected`, `auth_invalid` and `auth_required`.

### A number shows too many decimals

**Why:** the state of a sensor holds every decimal, and Home Assistant rounds it when it shows it. Before 4.9, the main
instance did not know the decimals chosen on the remote.

**Fix:** update to 4.9: the entity takes the decimals of the remote. To show others, open the settings of the entity on
the main instance and set its display precision. A change made on the remote while the link was down is not seen: set
it on the main instance.

### Duplicate entities ending in `_2`

**Why:** before 4.9, when a relayed entity's ID was already taken (by a local entity, or by an older registration),
Home Assistant registered it as `…_2`, while its states are still written to the original ID
([#363](https://github.com/custom-components/remote_homeassistant/issues/363)). The `_2` entry stays unavailable.

**Fix:** update to 4.9: the entity gets the original ID, the one with the state. The `_2` entries still unavailable
after that, **once every remote is connected**, are leftovers, of an import without the prefix for example: in
Settings → Devices & services → Entities, select them, then Delete selected. Before that, one can be the entity of a
remote that is not connected: deleting it loses its name and settings.

From 4.9, a `_2` entity that works comes from a second remote with the same entity ID, or from an ID you gave to another
entity: set an entity prefix in the options of each remote. When a local entity has the ID, the remote's is not relayed: set a prefix too.

### An entity ID changed after the update to 4.9, or a rename was undone

The update keeps the ID that has the state, the one automations and dashboards use. Two repairs, under Settings →
System → Repairs, list what is left:

- **Some entity IDs changed**: two remotes wrote to the same ID in turn. One keeps it, the entity of the other has a new
  ID. Update what uses it, or set an entity prefix in the options of each remote.
- **Renaming entities now works**: you had renamed these entities, and their state stayed under the first ID. That one is
  kept. Rename them again if you like. With the same name as the first time, Home Assistant leaves the history under
  the first ID, because that name already has some. If the name is taken by an unavailable leftover, remove it first.

While the other remote is not connected, an entity that shares its ID stays under it, as before the update.

### "This entity does not have a unique ID" or "You can only delete 0 of the 1 entities"

**Why:** Home Assistant does not delete an entity that an integration still provides. "Does not have a unique ID"
comes from the [`_2` case](#duplicate-entities-ending-in-_2), before 4.9: the state lives under an ID the registry does
not know.

**Fix:** exclude the entity in the integration options. From 4.9, disabling it does not stop its state yet (except
cameras). Once it is no longer relayed, delete the leftover in
Settings → Devices & services → Entities.

### Thousands of entities with repeated prefixes

**You see:** IDs like `light.home_garage_home_garage_desk`, and a registry that keeps growing.

**Why:** two instances relay each other: before 4.9, each one sends back what it received, with one more prefix
([#294](https://github.com/custom-components/remote_homeassistant/issues/294)).

**Fix:** update at least one of the two to 4.9: it no longer takes its own entities back, which ends the growth. One
that stays on an older version keeps one copy of its own entities. Then remove the leftovers in Settings → Devices & services → Entities,
filtered on Remote Home-Assistant.

This is about two instances. With three or more in a circle (A relays B, B relays C, C relays A), list only the
entities to relay (include entities) on at least one of them, never entities that are themselves relayed. Before 4.9,
do the same between two.

## "is not a valid option" when saving the options

**You see:** `User input malformed: fan.set_speed is not a valid option for dictionary value @ data['services']`, or
the same with `include_domains`, `exclude_entities`…

**Why:** the form only accepts what the remote reports right now. A saved value the remote no longer has (a removed
service, entity or domain, a disabled device), or many saved values while the link is down, are refused, and cannot be
unticked because they are not in the list
([#362](https://github.com/custom-components/remote_homeassistant/issues/362)).

**Fix:** update to 4.7 or later: the form accepts these values, and you can untick them. On 4.6 and earlier:
1. Check that the connection sensor shows `connected`, then open the options again.
2. Still refused: remove the remote and add it again, then set the options. Entity IDs stay the same.

With YAML, change the configuration, then call the `remote_homeassistant.reload` action.

## Actions

### Action not found on a relayed entity

**You see:** `Action lock.lock not found`, `Service not found` or `Call service failed`.

**Why:** Home Assistant checks that the action exists on the main instance before the integration forwards it. If the
domain (lock, cover, alarm_control_panel…) is not loaded on the main instance, the action does not exist there.

**Fix:** in the integration options, select the domain under "Load component (if not loaded)" (YAML:
`load_components:`).

### Actions that do not target an entity

Actions such as `hdmi_cec.volume`, or a script that lives on the remote, have no relayed entity to follow. Set up a
[proxy action](configuration.md#proxy-actions).

### KeyError: 'service_description_cache'

**Why:** before 4.8 ([#190](https://github.com/custom-components/remote_homeassistant/issues/190)): with proxy
services, the integration expects a cache that Home Assistant only creates once something needs action descriptions
(a script, the action list).

**Fix:** update to 4.8. Before, open Developer tools → Actions once, then reload the entry (⋮ → Reload).

### An action did nothing on the remote

**From 4.8** the log says why: `remote 4F2K9Q refused light.turn_on for light.desk: …` when the remote refused it
(an admin-only action with a non-admin token, a device that is offline), or `… was not sent to remote 4F2K9Q` when the
link was down. Actions are not kept for later: a gate or a heater acting hours after the call would be worse. Proxy
actions fail at once with the reason, so the automation that called them stops there.

## Cameras show no image, pictures are blank

**From 4.7**, a remote camera is a camera entity on the main instance. Its still image and its live view come from the
remote, through the link, only while someone looks at them; nothing extra goes over the link otherwise.
- The live view is built from still images, one per second (no HLS or WebRTC stream: the remote does not share
  its stream source). Several people watching the same camera share the same images, as long as the remote
  answers faster than the image rate. If the remote misses an image, the live view shows the last one for up to
  10 seconds before it stops.
- Data: each image costs what the remote's snapshot weighs (often 20 to 300 kB). A dashboard card refreshes every
  10 seconds while open; a live view pulls one image per second, so a wall tablet left on a live view uses the link
  all day. On a metered link, use a picture card rather than a live view, and prefer a camera's low-resolution entity.
  From 4.8, "Seconds between camera images" in the options sets how often a camera may ask the remote for an image.
  To stop the images altogether, add `camera` to "Exclude domains" in the options: the cameras are then not relayed.
- `camera.turn_on`, `turn_off` and motion detection go to the remote camera.
- Changed in 4.7: `camera.snapshot` now saves the image on the main instance, not on the remote's disk.
  `camera.record` and `camera.play_stream` no longer reach the remote and fail on the main instance; call them on
  the remote itself, for example from an automation there. Other actions aimed at a relayed camera (`onvif.ptz` and
  the like) no longer reach the remote either: add them under "Remote Services" in the options, then call the
  prefixed action with the entity ID the camera has on the remote.
- During a drop the camera shows unavailable; a camera removed on the remote shows unavailable and can be deleted.
- A camera keeps the entity ID it had before 4.7. If a local camera already holds that ID, the remote one gets a
  `_2` ID and the log says `camera shown as camera.x_2, because camera.x belongs to another entity`: rename one of
  them in Settings → Devices & services → Entities.

**Before 4.7**, relayed cameras are plain states, so the live view fails (`Camera not found`), and pictures load only
if your browser can reach the remote directly, over HTTPS when your dashboard uses HTTPS. Workaround: add the camera
directly on the main instance from its own stream, for example through go2rtc.

Pictures of people and media artwork still point to the remote: they load only if your browser can reach it.
Integration icons (`/api/brands/`, on update entities for example) come from the main instance from 4.7 on;
before, they failed with `403: Forbidden`.
