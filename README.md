[![License][license-shield]](LICENSE.md)

[![hacs][hacsbadge]][hacs]
![Project Maintenance][maintenance-shield]

<img align="left" width="80" height="80" src="icons/icon.png" alt="App icon">

# Remote Home-Assistant

_Link several Home Assistant instances together._

The main instance shows the entities of one or more remote instances as its own, and sends them its actions. A remote can be another house, a garage, a Raspberry Pi next to a Z-Wave or Zigbee stick: you keep one dashboard and one set of automations.

**What it does**

- **One dashboard, several servers:** states, attributes and cameras of each remote, under a prefix you choose. Actions on these entities are sent to the remote.
- **Only what you want:** choose by domain, integration, label, area, entity or pattern. On a metered link, what you leave out is not even sent (remote on Home Assistant 2024.9 or later).
- **Made for links that drop:** it reconnects by itself, and the entities stay, `unavailable`, until it does.
- **Yours to arrange:** rename the entities, set their area, icon or labels; it all survives restarts and outages.
- **All in the interface:** setup, options and a new address or token, in 14 languages. YAML works too.

**How it is kept reliable**

- Follows the [Gold rules](custom_components/remote_homeassistant/quality_scale.yaml) of Home Assistant's [quality scale](https://developers.home-assistant.io/docs/core/integration-quality-scale/). Our own assessment, with the exemptions explained: Home Assistant only grades its built-in integrations.
- Each change runs over 600 tests, on the oldest supported Home Assistant and the current one. Each change to the code also links real instances of different versions. At least 95 % of the code is covered.
- No cloud service needed, and the diagnostics leave out tokens and addresses.

## What is relayed

| From the remote | On the main instance |
|---|---|
| States and attributes of its entities | Same states, under the prefix you choose, filtered by your options |
| Decimals shown for a number | The same, unless you choose others here |
| Actions on a relayed entity (`light.turn_on`…) | Forwarded to the remote; a refusal is written to the log |
| Cameras | Camera entities; images fetched from the remote when someone looks (live view: 1 image per second, or fewer on a [metered link](docs/filtering.md#data-usage-on-a-metered-link); no video stream) |
| `state_changed` events | Always (that is how states arrive). From Home Assistant 2024.9 on the remote, only for the entities your filter keeps, and only what changed: less data on metered links |
| Repairs (restart required, add-on to update…) | Shown under Settings → System → Repairs, named after the remote. One that only asks for a confirmation, like a restart, is fixed from here: you confirm, it runs on the remote (administrator token). The others link to the remote. Gone once fixed there. Only the remote's own repairs, not those it shows from its own remotes. Can be turned off per remote, in the options |
| Other events | Only those listed under ["Subscribed events"](docs/filtering.md#subscribed-events) |
| Actions without an entity (`hdmi_cec.volume`, a script) | Only through a [proxy action](docs/configuration.md#proxy-actions) |
| Action responses (weather forecasts, to-do items, calendar events) | Not relayed |
| Device grouping and configuration/diagnostic categories | Optional, for [selected ordinary entities](docs/configuration.md#copy-device-grouping-and-categories); local entity IDs are kept |
| Areas, labels, history recorded during an outage | Not relayed; areas and labels of the remote can choose what is relayed |

Each remote also has three sensors of its own: **Connectivity**, on while the link is up, for your automations; **Connection**, which tells why it is not (connecting, token refused…); **Data received**, how much data came in since the link started.

During an outage, actions are not kept for later: an action called while the link is down is written to the log and dropped.

## How it works

The remote only answers a small discovery page. The main instance does the rest through the websocket API every Home Assistant already has: one link per remote, states and events in, actions out, camera images only when someone looks. Diagrams and details: [How it works](docs/how-it-works.md).

## Compatibility

- **Main instance:** Home Assistant 2024.12 or later (tested on 2024.12 and the current release).
- **Remote instance:** any Home Assistant from 0.111, with this integration set up as a remote node. Some features need a more recent remote; an older one keeps working without them:
  - filtering on the remote, so that it sends only what passes the filter: 2024.9;
  - filters by label: 2024.4;
  - filters by area or integration, hidden entities left out: 2023.3;
  - following an entity renamed on the remote, same number of decimals: 2023.3.
- **Versions of the integration:** the remote node only serves a discovery page, unchanged since 4.0 apart from the version number added in 4.7. Main and remote can be updated in any order; a remote you cannot reach can stay on its version.

## Installation

The integration *must* be installed on both instances: with HACS (install, then restart), or by copying the `custom_components/remote_homeassistant` folder into your [custom_components folder](https://developers.home-assistant.io/docs/creating_integration_file_structure/#where-home-assistant-looks-for-integrations).

1. **Remote instance**: Settings → Devices & services → Add integration → Remote Home-Assistant → *Setup as remote node*, then create a long-lived access token (user profile → Security).
2. **Main instance**: Settings → Devices & services → Add integration → Remote Home-Assistant → *Add a remote node*, with the host, the port and the token.
3. **Main instance**: add a prefix and choose what is relayed. You can change both later with Configure.

Details, YAML and every option: [Configuration](docs/configuration.md).

## Documentation

| Page | What is in it |
|---|---|
| [How it works](docs/how-it-works.md) | The link, a connection step by step, the path of a state and of an action, outages, known limitations. With diagrams |
| [Examples](docs/examples.md) | What it is for, automations to copy |
| [Configuration](docs/configuration.md) | Setup on both instances, options, changing the address or the token, a dedicated user, YAML, proxy actions, removal |
| [Choosing what is relayed](docs/filtering.md) | Only and Never (domains, integrations, labels, areas, patterns, hidden entities), filters above / below, subscribed events, data usage on a metered link |
| [Troubleshooting](docs/troubleshooting.md) | The common problems and their fixes, and what to attach to a bug report |

## Troubleshooting

The most common problems, with their fixes, are in the [troubleshooting guide](docs/troubleshooting.md):

- **Invalid credentials**: wrong or revoked token, a user limited to the local network, an IP banned by the remote, or "Secure" not matching the port.
- **"Remote Home-Assistant is not loaded on this host"** (before 4.7: "You need to install Remote Home Assistant on this host"): the integration is not loaded on the remote (add it there as "Setup as remote node").
- **Failed to connect**: host without `http://` or port, 443 behind a proxy or Cloudflare, websockets allowed by the proxy.
- **Only one of two remotes connects**: a copied remote shares the other's instance ID; delete `.storage/core.uuid` on it and restart.
- **"… is not a valid option" in the options**: fixed in 4.7; before, values the remote no longer has block the form.
- **Duplicate `_2` entities, entities that cannot be deleted, endless prefixes, missing actions, cameras.**

To report a bug, attach the diagnostics file (4.7 and later: ⋮ next to the remote → Download diagnostics). It leaves out tokens, addresses and instance IDs.

## Roadmap

What comes next, version by version, is in the [roadmap](https://github.com/custom-components/remote_homeassistant/issues/430) and the [milestones](https://github.com/custom-components/remote_homeassistant/milestones). Add a 👍 to an issue you need: it helps decide what comes first.

---

See also the discussion on https://github.com/home-assistant/home-assistant/pull/13876 and https://github.com/home-assistant/architecture/issues/246 for this component

[hacs]: https://github.com/hacs/integration
[hacsbadge]: https://img.shields.io/badge/HACS-Custom-orange.svg?style=for-the-badge
[license-shield]: https://img.shields.io/github/license/lukas-hetzenecker/home-assistant-remote.svg?style=for-the-badge
[maintenance-shield]: https://img.shields.io/badge/maintainer-lukas--hetzenecker-blue.svg?style=for-the-badge
