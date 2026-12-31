# Configuration

- [Set up the remote instance](#set-up-the-remote-instance)
- [Add the remote on the main instance](#add-the-remote-on-the-main-instance)
- [Options](#options)
- [Change the address or the token](#change-the-address-or-the-token)
- [A dedicated user for the link](#a-dedicated-user-for-the-link)
- [YAML](#yaml)
- [Missing components](#missing-components)
- [Proxy actions](#proxy-actions)
- [Actions](#actions)
- [Removal](#removal)

```mermaid
flowchart LR
  subgraph remote["Remote instance"]
    A["1. Install the integration"] --> B["2. Add it as<br/>Setup as remote node"]
    B --> C["3. Create a long-lived<br/>access token"]
  end
  subgraph main["Main instance"]
    D["4. Install the integration"] --> E["5. Add a remote node:<br/>host, port, token"]
    E --> F["6. Prefixes,<br/>what is relayed"]
  end
  C -->|"token"| E
```

## Set up the remote instance

1. Install the integration (HACS, or copy `custom_components/remote_homeassistant`) and restart.
2. Settings → Devices & services → Add integration → Remote Home-Assistant → **Setup as remote node**. Or add this to `configuration.yaml`:

   ```yaml
   remote_homeassistant:
     instances:
   ```

3. Create a long-lived access token: user profile → Security → Long-lived access tokens → Create token. A [dedicated user](#a-dedicated-user-for-the-link) is better than your own.

That is all on the remote: it only answers a discovery page. It can stay on any 4.x version.

## Add the remote on the main instance

Settings → Devices & services → Add integration → Remote Home-Assistant → **Add a remote node**. Home Assistant instances found on the network also show under "Discovered", with the host and port filled in.

<img src="https://raw.githubusercontent.com/lukas-hetzenecker/home-assistant-remote/master/img/device.png" height="400"/>

| Field | What to enter |
|---|---|
| Host | Host name or IP address of the remote, without `http://` and without a path |
| Port | 8123 by default; 443 behind a reverse proxy or a tunnel |
| Access token | The long-lived access token created on the remote |
| Maximum Message Size | Largest message accepted from the remote, in bytes (16 MiB). Raise it if a large remote disconnects right after connecting |
| Secure | Use https and wss: on for a reverse proxy or a tunnel |
| Verify SSL | Check the remote's certificate: off only for a self-signed certificate |

The next step asks for the prefixes and what is relayed, before anything is created here (from 4.9). Both are the same as in the [options](#options), where you can change them later. Leave everything empty to relay every entity under its own ID.

- **The same entity IDs here, or on another remote?** Set an entity prefix. An entity whose ID is taken by one of this instance is not relayed, and two remotes with the same ID get in each other's way.
- **Adding a remote you removed?** Give it the same prefix: recent versions of Home Assistant then bring back the names, areas and labels you gave its entities, for 30 days.
- **No entity in the lists?** The remote did not answer in time. Type domains, entity IDs or patterns, or submit and choose later in the options.

## Options

Settings → Devices & services → Remote Home-Assistant → **Configure**. Four steps:

| Step | Option | Effect |
|---|---|---|
| 1 | Entity prefix | Added in front of the relayed entity IDs (`garage_` makes `switch.garage_pump`). Changing it changes the entity IDs, except those you renamed here; settings and history follow (from 4.9) |
| 1 | Entity name prefix | Added in front of the relayed names |
| 1 | Load component | Integrations to load here so that the actions of relayed entities exist (see [Missing components](#missing-components)) |
| 1 | Service prefix, Remote Services | [Proxy actions](#proxy-actions) |
| 1 | Seconds between camera images | Each camera asks the remote for one image at most this often; meanwhile the last image is shown again. Empty: one per second in a live view. See [Data usage](filtering.md#data-usage-on-a-metered-link) |
| 1 | Copy device grouping and categories for these remote entities | None by default. See [Copy device grouping and categories](#copy-device-grouping-and-categories) (from 4.9) |
| 1 | Show the remote's repairs | On by default: they show under Settings → System → Repairs, named after the remote. Off: they stay on the remote only (from 4.8.2). Not available in YAML |
| 2 | Only / Never | What is relayed, by domain, integration, label, area, entity or pattern, hidden entities or not. Only empty: everything. Never wins over Only. See [Choosing what is relayed](filtering.md#only-and-never) |
| 3 | Filters | Ignore numeric states above or below a value, for entities matching a pattern (`sensor.*_power`) and a unit. See [filters](filtering.md#ignore-outliers-filters-above--below) |
| 4 | Subscribed events | Event types of the remote fired here as well. See [subscribed events](filtering.md#subscribed-events) |

Saving the options reconnects the link: relayed entities are written again within seconds.

## Change the address or the token

From 4.8: Settings → Devices & services → Remote Home-Assistant, ⋮ next to the remote → **Reconfigure**. It must be the same remote (its instance ID is checked); entities and options are kept. Leave the token empty to keep the current one.

When the remote refuses the token, the link stops trying (so that the remote does not ban the main instance) and Home Assistant asks for a new token under Settings → Devices & services. Remotes set up in YAML are changed in `configuration.yaml`, then `remote_homeassistant.reload`; if the fix was on the remote (same token), reload the entry instead: ⋮ next to the remote → Reload.

## A dedicated user for the link

The token does not need an administrator. On the remote:

1. Settings → People → Add person. "Administrator" off; "Can only log in from the local network" off if the main instance connects from elsewhere.
2. Log in as this user once and create its long-lived access token.
3. Use that token on the main instance.

| Works with a non-administrator token | Refused to it |
|---|---|
| States, actions on entities, proxy actions, cameras | Actions reserved to administrators (restarting the remote, for one) |
| `state_changed` and `service_registered` events | Events outside the list Home Assistant allows to every user; the log says `remote … does not send the … events: Unauthorized` |

Revoking the token, or deleting the user, cuts the link at once.

## YAML

Remotes can also be set up in `configuration.yaml` of the main instance. They show in Settings → Devices & services like the others, but are changed in the file; `remote_homeassistant.reload` applies the changes without a restart. A remote added from the UI is not changed by the YAML (from 4.9): the log says so when it is in both.

Simple example:

```yaml
remote_homeassistant:
  instances:
  - host: raspberrypi.local
    access_token: !secret remote_token
```

Full example:

```yaml
remote_homeassistant:
  instances:
  - host: localhost
    port: 8124
    access_token: !secret first_token
  - host: localhost
    port: 8125
    secure: true
    verify_ssl: false
    access_token: !secret second_token
    entity_prefix: "instance02_"
    entity_friendly_name_prefix: "Instance02 "
    include:
      domains:
      - sensor
      - switch
      - group
      entities:
      - vacuum.robot
      - sensor.*_battery
    exclude:
      domains:
      - persistent_notification
      entities:
      - group.all_switches
      labels:
      - private
    filter:
    - entity_id: sensor.faulty_pc_energy
      above: 100
    - unit_of_measurement: W
      below: 0
      above: 1000
    - entity_id: sensor.faulty_*_power
      unit_of_measurement: W
      below: 500
    subscribe_events:
    - zwave_js_notification
    load_components:
    - vacuum
    service_prefix: instance02_
    services:
    - hdmi_cec.volume
```

<details>
<summary>Every key</summary>

| Key | Type | Default | Description |
|---|---|---|---|
| `host` | string | required | Host name or IP address of the remote instance |
| `port` | int | 8123 | Port of the remote instance |
| `secure` | bool | false | Use TLS (https, wss) |
| `verify_ssl` | bool | true | Check the remote's certificate |
| `access_token` | string | required | Long-lived access token of the remote |
| `max_message_size` | int | 16777216 | Largest message accepted from the remote, in bytes |
| `entity_prefix` | string | | Prefix of the relayed entity IDs |
| `entity_friendly_name_prefix` | string | | Prefix of the relayed names |
| `include` | mapping | everything | Only: `domains`, `entities` (IDs or patterns), `labels` (label IDs, remote 2024.4+), `areas` (area IDs), `integrations` (such as `mqtt`) |
| `exclude` | mapping | nothing | Never, same keys, and `hidden: true` for the entities hidden on the remote. Wins over `include` |
| `filter` | list | | Each item: `entity_id` (pattern), `unit_of_measurement`, `above`, `below`. See [filters](filtering.md#ignore-outliers-filters-above--below) |
| `subscribe_events` | list | | Other event types of the remote fired on the main instance. State changes always come through |
| `load_components` | list | | Integrations to load on the main instance, see [Missing components](#missing-components) |
| `service_prefix` | string | `remote_` | Prefix of the proxy actions. Must be unique for all remotes |
| `services` | list | | Actions of the remote to mirror as [proxy actions](#proxy-actions) |
| `registry_metadata_entities` | list | | Entity IDs on the remote whose device and category are copied, see [Copy device grouping and categories](#copy-device-grouping-and-categories) |
| `camera_interval` | number, 0 to 3600 | | Seconds between two images of a camera asked of the remote, see [Data usage](filtering.md#data-usage-on-a-metered-link) |

</details>

## Missing components

An action on a relayed entity must exist on the main instance (see [the path of an action](how-it-works.md#the-path-of-an-action)). If the remote has a domain the main instance does not load (`vacuum`, say), list it under "Load component" in the options, or `load_components` in YAML. Otherwise the call fails with `Call service failed` or "Action not found".

```yaml
remote_homeassistant:
  instances:
  - host: 10.0.0.2
    access_token: !secret remote_token
    load_components:
    - vacuum
```

## Proxy actions

Some integrations handle their actions without an entity, such as `hdmi_cec.volume` or a script. Those cannot be forwarded like actions on entities. A proxy action mirrors one of them: it is registered on the main instance, and calling it calls the action of the remote. Errors come back to the main instance.

```mermaid
sequenceDiagram
  participant A as Automation
  participant M as Main instance
  participant R as Remote instance
  A->>M: hdmi_cec.remote_volume
  M->>R: hdmi_cec.volume, same data
  R-->>M: done, or the error
  M-->>A: done, or the error
```

The proxy action is named `<domain>.<service prefix><action>`: with the prefix `remote_`, `hdmi_cec.volume` becomes `hdmi_cec.remote_volume`. Choose them in the options (step 1, Service prefix and Remote Services), or in YAML:

```yaml
remote_homeassistant:
  instances:
  - host: 10.0.0.2
    access_token: !secret remote_token
    service_prefix: remote_
    services:
    - hdmi_cec.volume
```

Who can call them on the main instance: administrators and automations, and the users allowed to control every entity, except for the actions Home Assistant reserves to administrators (`homeassistant.restart`, `hassio.*`, any `reload`). The main instance only knows which ones are reserved for the integrations it has itself: with [a dedicated user](#a-dedicated-user-for-the-link) that is not an administrator, the remote refuses them all.

During an outage a proxy action fails at once. Action responses (weather forecasts, to-do items) are not relayed. A remote that refuses to list its actions still relays its states; its proxy actions are not available, and the log says so.

## Actions

- `remote_homeassistant.reload`: reads the YAML configuration again and applies it to the remotes set up from YAML. Remotes added from the UI are not changed.
- Proxy actions: each action of the remote selected under "Remote Services" exists on the main instance as `<domain>.<service prefix><action>`, see [Proxy actions](#proxy-actions).

## Copy device grouping and categories

Since 4.9. Select **Copy device grouping and categories for these remote entities** in the
connection options, or list exact remote entity IDs in YAML. Patterns such as
`sensor.*_battery` are refused here, unlike in the filters:

```yaml
remote_homeassistant:
  instances:
  - host: 10.0.0.2
    access_token: !secret remote_ha_access_token
    registry_metadata_entities:
    - switch.pump
    - number.timer
```

Only selected ordinary state entities that pass the normal inclusion/exclusion
filters receive device grouping and configuration/diagnostic categories. Camera
platform entities keep their existing behavior. Existing entity IDs and unique
IDs are preserved; device identities are namespaced by remote instance.

Metadata is read in the background using the remote's display entity registry
and device registry. States continue without waiting for metadata, including
when those reads are refused, unsupported or time out. A refused device list
keeps an existing device link; a successful list showing a removed device clears
it. New entities and remote registry changes are applied without reconnecting.

Deselecting an entity restores the registry fields this option changed, including
across reloads and restarts. Later local edits to those fields are retained,
including through subsequent state updates and metadata refreshes.
Local names, areas and other user customizations are not copied from the remote;
rename entities locally through Home Assistant as usual. No device-control
commands are issued.

A device removed from the remote stays here with its entities and their settings, in case it
comes back. To remove it for good, open its page, then ⋮ → Delete: its entities go with it.
Home Assistant refuses while the remote still has the device and entities here use it.

## Removal

On the main instance:

1. Settings → Devices & services → Remote Home-Assistant, then ⋮ next to the remote → Delete. The relayed states go away at once and, from 4.9, the entities with them.
2. If this remote is in `configuration.yaml`, remove its item under `instances:` there (the whole `remote_homeassistant:` section when it is the last one), otherwise it is added again at the next restart.
3. Relayed entities still listed under Settings → Devices & services → Entities, left by a version before 4.9 (shown as no longer provided by the integration) can be selected and deleted there.
4. To remove the integration itself, once no remote is left: remove it in HACS, or delete the `custom_components/remote_homeassistant` folder, and restart Home Assistant.

On the remote instance: delete the "Remote instance" entry and the `remote_homeassistant:` line of `configuration.yaml`, then step 4. You can also revoke the long-lived access token of the link (user profile → Security).
