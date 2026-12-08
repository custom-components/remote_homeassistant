[![License][license-shield]](LICENSE.md)

[![hacs][hacsbadge]][hacs]
![Project Maintenance][maintenance-shield]

<img align="left" width="80" height="80" src="icons/icon.png" alt="App icon">

# Remote Home-Assistant

_Component to link multiple Home-Assistant instances together._

**This component will set up the following platforms.**

Platform | Description
-- | --
`remote_homeassistant` | Link multiple Home-Assistant instances together .

The main instance connects to the Websocket APIs of the remote instances (already enabled out of box), the connection options are specified via the `host`, `port`, and `secure` configuration parameters. If the remote instance requires an access token to connect (created on the Profile page), it can be set via the `access_token` parameter. To ignore SSL warnings in secure mode, set the `verify_ssl` parameter to false.

After the connection is completed, the remote states get populated into the master instance.
The entity ids can optionally be prefixed via the `entity_prefix` parameter.

The entity friendly names can optionally be prefixed via the `entity_friendly_name_prefix` parameter.

The component keeps track which objects originate from which instance. Whenever a service is called on an object, the call gets forwarded to the particular remote instance.

When the connection to the remote instance is lost, the relayed entities stay, `unavailable` with their attributes, until it is back (from 4.8; before, they were removed). The connection sensor of each remote shows the state of its link.

A possible use case for this is to be able to use different Z-Wave networks, on different Z-Wave sticks (with the second one possible running on another computer in a different location).


## What is relayed

| From the remote | On the main instance |
|---|---|
| States and attributes of its entities | Same states, under the prefix you choose, filtered by your options |
| Actions on a relayed entity (`light.turn_on`…) | Forwarded to the remote; a refusal is written to the log |
| Cameras | Camera entities; images fetched from the remote when someone looks (live view: 1 image per second, no video stream) |
| `state_changed` events | Always (that is how states arrive). From Home Assistant 2024.9 on the remote, only for the entities your filter keeps, and only what changed: less data on metered links |
| Other events | Only those listed under "Subscribed events" |
| Actions without an entity (`hdmi_cec.volume`, a script) | Only through a [proxy service](#proxy-services) |
| Action responses (weather forecasts, to-do items, calendar events) | Not relayed |
| Devices, areas, labels, history recorded during an outage | Not relayed; areas and labels of the remote can choose what is relayed |

During an outage, actions are not kept for later: an action called while the link is down is written to the log and dropped.

## Compatibility

- **Main instance:** Home Assistant 2024.12 or later (tested on 2024.12 and the current release).
- **Remote instance:** any Home Assistant from 0.111, with this integration set up as a remote node. The main instance only uses websocket commands every release since 0.111 knows.
- **Versions of the integration:** the remote node only serves a discovery page, unchanged since 4.0 apart from the version number added in 4.7. Main and remote can be updated in any order; a remote you cannot reach can stay on its version.

## Installation

This component *must* be installed on both the main and remote instance of Home Assistant

If you use HACS:

1. Click install.

Otherwise:

1. To use this plugin, copy the `remote_homeassistant` folder into your [custom_components folder](https://developers.home-assistant.io/docs/creating_integration_file_structure/#where-home-assistant-looks-for-integrations).


**Remote instance**

On the remote instance you also need to add this to `configuration.yaml`:

```yaml
remote_homeassistant:
  instances:
```

This is not needed on the main instance.

## Configuration (main instance)

### Web (Config flow)

1. Add a new Remote Home-Assistant integration

<img src="https://raw.githubusercontent.com/lukas-hetzenecker/home-assistant-remote/master/img/setup.png" height="400"/>

2. Specify the connection details to the remote instance

<img src="https://raw.githubusercontent.com/lukas-hetzenecker/home-assistant-remote/master/img/device.png" height="400"/>

You can generate an access token in the by logging into your remote instance, clicking on your user profile icon, and then selecting "Create Token" under "Long-Lived Access Tokens".

Check "Secure" if you want to connect via a secure (https/wss) connection

| Field | What to enter |
|---|---|
| Host | Host name or IP address of the remote, without `http://` and without a path |
| Port | 8123 by default; 443 behind a reverse proxy or a tunnel |
| Access token | A long-lived access token created on the remote (see [a dedicated user](#a-dedicated-user-for-the-link)) |
| Maximum Message Size | Largest message accepted from the remote, in bytes (16 MiB). Raise it if a large remote disconnects right after connecting |
| Secure | Use https and wss: on for a reverse proxy or a tunnel |
| Verify SSL | Check the remote's certificate: off only for a self-signed certificate |

3. After the instance is added, you can configure additional Options by clicking the "Options" button.

<img src="https://raw.githubusercontent.com/lukas-hetzenecker/home-assistant-remote/master/img/options.png" height="200"/>

4. You can configure an optional prefix that gets prepended to all remote entities (if unsure, leave this blank).

<img src="https://raw.githubusercontent.com/lukas-hetzenecker/home-assistant-remote/master/img/step1.png" height="200"/>

Click "Submit" to proceed to the next step.

5. Choose what is relayed: see [Choosing what is relayed](#choosing-what-is-relayed).

The options, step by step:

| Step | Option | Effect |
|---|---|---|
| 1 | Entity prefix | Added in front of the relayed entity IDs (`garage_` makes `switch.garage_pump`). Changing it changes every entity ID |
| 1 | Entity name prefix | Added in front of the relayed names |
| 1 | Load component | Integrations to load here so that the actions of relayed entities exist (see [Missing Components](#missing-components)) |
| 1 | Service prefix, Remote Services | [Proxy services](#proxy-services) |
| 2 | Only / Never | What is relayed, by domain, label, area, entity or pattern. Only empty: everything. Never wins over Only |
| 3 | Filters | Ignore numeric states above or below a value, for entities matching a pattern (`sensor.*_power`) and a unit |
| 4 | Subscribed events | Event types of the remote fired here as well |

Saving the options reconnects the link: relayed entities are written again within seconds.

#### Choosing what is relayed

Step 2 has two parts:

- **Only**: relay only what is listed. Leave it empty to relay everything.
- **Never**: never relay what is listed, even when Only lists it.

Each part takes:

- **Domains**, such as `light` or `sensor`;
- **Labels** and **Areas** of the remote. An entity has a label or an area when the label or area is set on it or on its device. A label added or removed on the remote applies within seconds, without a reload. The remote needs Home Assistant 2024.4 or later for labels;
- **Entities and patterns**: entity IDs, or patterns where `*` stands for any text and `?` for one character. For example, `sensor.*_battery` matches every battery sensor, including those added later.

| You want | Only | Never |
|---|---|---|
| Everything except a few | (empty) | `light.attic`, label `Private` |
| Only a few | domain `climate`, `sensor.*_temperature` | (empty) |
| Only the lights, except the garage | domain `light` | area `Garage` |

When the remote runs Home Assistant 2024.9 or later, it sends only the entities that pass the filter, and only what changes in them. An older remote sends everything and the main instance filters, as before 4.8. The diagnostics say which with `filtered_by_remote`.

### Change the address or the token

From 4.8: Settings → Devices & services → Remote Home-Assistant, ⋮ next to the remote → Reconfigure. It must be the same remote (its instance ID is checked); entities and options are kept. When the remote refuses the token, the link stops trying (so that the remote does not ban the main instance) and Home Assistant asks for a new token under Settings → Devices & services. Remotes set up in YAML are changed in `configuration.yaml`.

### A dedicated user for the link

The token does not need an administrator. On the remote, create a user for the link (Settings → People → Add person, "Can only log in from the local network" off if the main instance connects from elsewhere, "Administrator" off), log in as this user once to create its long-lived access token, and use that token. States, actions on entities, proxy services, cameras and the `state_changed` and `service_registered` events work. The remote refuses to a non-administrator: actions reserved to administrators (restarting the remote, for one) and the events outside the list Home Assistant allows to every user; the log then says `remote … does not send the … events: Unauthorized`. Revoking the token, or deleting the user, cuts the link at once.



---

or via..

### YAML

To integrate `remote_homeassistant` into Home Assistant, add the following section to your `configuration.yaml` file:

Simple example:

```yaml
# Example configuration.yaml entry
remote_homeassistant:
  instances:
  - host: raspberrypi.local
```


Full example:

```yaml
# Example configuration.yaml entry
remote_homeassistant:
  instances:
  - host: localhost
    port: 8124
  - host: localhost
    port: 8125
    secure: true
    verify_ssl: false
    access_token: !secret access_token
    entity_prefix: "instance02_"
    entity_friendly_name_prefix: "Instance02 "
    include:
      domains:
      - sensor
      - switch
      - group
      entities:
      - zwave.controller
      - zwave.desk_light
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
    - state_changed
    - service_registered
    - zwave.network_ready
    - zwave.node_event
    load_components:
    - zwave
```

```
host:
  host: Hostname or IP address of remote instance.
  required: true
  type: string
port:
  description: Port of remote instance.
  required: false
  type: int
secure:
  description: Use TLS (wss://) to connect to the remote instance.
  required: false
  type: bool
verify_ssl:
  description: Enables / disables verification of the SSL certificate of the remote instance.
  required: false
  type: bool
  default: true
access_token:
  description: Access token of the remote instance, if set.
  required: false
  type: string
max_message_size:
  description: Maximum message size, you can expand size limit in case of an error.
  required: false
  type: int
entity_prefix:
  description: Prefix for all entities of the remote instance.
  required: false
  type: string
entity_friendly_name_prefix:
  description: Prefix for all entity friendly names of the remote instance.
  required: false
  type: string
include:
  description: Configures what should be included from the remote instance. Values set by the exclude lists will take precedence.
  required: false
  default: include everything
  type: mapping of
    entities:
      description: The list of entity IDs or patterns (`*` any text, `?` one character, e.g. `sensor.*_battery`) to be included from the remote instance
      type: list
    domains:
      description: The list of domains to be included from the remote instance
      type: list
    labels:
      description: Label IDs of the remote (on the entity or its device) whose entities are included. Remote with Home Assistant 2024.4 or later
      type: list
    areas:
      description: Area IDs of the remote (of the entity, else of its device) whose entities are included
      type: list
exclude:
  description: Configures what should be excluded from the remote instance
  required: false
  default: exclude nothing
  type: mapping of
    entities:
      description: The list of entity IDs or patterns (e.g. `sensor.secret_*`) to be excluded from the remote instance
      type: list
    domains:
      description: The list of domains to be excluded from the remote instance
      type: list
    labels:
      description: Label IDs of the remote whose entities are excluded
      type: list
    areas:
      description: Area IDs of the remote whose entities are excluded
      type: list
filter:
  description: Filters out states above or below a certain threshold, e.g. outliers reported by faulty sensors
  required: false
  type: list of
    entity_id:
      description: which entities the filter should match, supports wildcards
      required: false
      type: string
    unit_of_measurement
      description: which units of measurement the filter should match
      required: false
      type: string
    above:
      description: states above this threshold will be ignored
      required: false
      type: float
    below:
      description: states below this threshold will be ignored
      required: false
      type: float
subscribe_events:
  description: Further list of events, which should be forwarded from the remote instance. If you override this, you probably will want to add state_changed!!
  required: false
  type: list
  default: 
  - state_changed
  - service_registered
load_components:
  description: Load components of specified domains only present on the remote instance, e.g. to register services that would otherwise not be available.
  required: false
  type: list
service_prefix: garage_
  description: Prefix used for proxy services. Must be unique for all instances.
  required: false
  type: str
  default: remote_
services:
  description: Name of services to set up proxy services for.
  required: false
  type: list
```

## Special notes 

### Missing Components

If you have remote domains (e.g. `switch`), that are not loaded on the main instance you need to list them under `load_components`, otherwise you'll get a `Call service failed` error.

E.g. on the master:

```yaml
remote_homeassistant:
  instances:
  - host: 10.0.0.2
    load_components:
    - zwave
```

to enable all `zwave` services. This can also be configured via options under Configuration->Integrations.

### Proxy Services

Some components do not use entities to handle service calls, but handle the
service calls themselves. One such example is `hdmi_cec`. This becomes a
problem as it is not possible to forward the service calls properly. To work
around this limitation, it's possible to set up a *proxy service*.

A proxy service is registered like a new service on the master instance, but
it mirrors a service on the remote instance. When the proxy service is called
on the master, the mirrored service is called on the remote instance. Any
error is propagated back to the master. To distinguish proxy services from
regular services, a service prefix must be provided.

Example: If a proxy service is set up for `hdmi_cec.volume` with service
prefix `remote_`, a new service called `hdmi_cec.remote_volume` will be
registered on the master instance. When called, the actual call will be forwarded
to `hdmi_cec.volume` on the remote instance. The YAML config would
look like this:

```yaml
remote_homeassistant:
  instances:
  - host: 10.0.0.
    service_prefix: remote_
    services:
      - hdmi_cec.volume
```

This can also be set up via Options for the integration under
Configuration -> Integrations.

## Actions

- `remote_homeassistant.reload`: reads the YAML configuration again and applies it to the remotes set up from YAML. Remotes added from the UI are not changed.
- Proxy actions: each action of the remote selected under "Remote Services" exists on the main instance as `<domain>.<service prefix><action>`, see [Proxy Services](#proxy-services).

## Removal

On the main instance:

1. Settings → Devices & services → Remote Home-Assistant, then ⋮ next to the remote → Delete. The relayed states go away at once.
2. Remove the `remote_homeassistant:` section from `configuration.yaml` if you used YAML, otherwise the remote is added again at the next restart.
3. Relayed entities still listed under Settings → Entities (shown as no longer provided by the integration) can be selected and deleted there.
4. Remove the integration in HACS, or delete the `custom_components/remote_homeassistant` folder, and restart Home Assistant.

On the remote instance: delete the "Remote instance" entry and the `remote_homeassistant:` line of `configuration.yaml`, then steps 4. You can also revoke the long-lived access token of the link (user profile → Security).

## Troubleshooting

The most common problems, with their fixes, are in the [troubleshooting guide](docs/troubleshooting.md):

- **Invalid credentials**: wrong or revoked token, a user limited to the local network, an IP banned by the remote, or "Secure" not matching the port.
- **"Remote Home-Assistant is not loaded on this host"** (before 4.7: "You need to install Remote Home Assistant on this host"): the integration is not loaded on the remote (add it there as "Setup as remote node").
- **Failed to connect**: host without `http://` or port, 443 behind a proxy or Cloudflare, websockets allowed by the proxy.
- **Only one of two remotes connects**: a copied remote shares the other's instance ID; delete `.storage/core.uuid` on it and restart.
- **"… is not a valid option" in the options**: fixed in 4.7; before, values the remote no longer has block the form.
- **Duplicate `_2` entities, entities that cannot be deleted, endless prefixes, missing actions, cameras.**

To report a bug, attach the diagnostics file (4.7 and later: ⋮ next to the remote → Download diagnostics). It leaves out tokens, addresses and instance IDs.

---

See also the discussion on https://github.com/home-assistant/home-assistant/pull/13876 and https://github.com/home-assistant/architecture/issues/246 for this component

[hacs]: https://github.com/hacs/integration
[hacsbadge]: https://img.shields.io/badge/HACS-Custom-orange.svg?style=for-the-badge
[license-shield]: https://img.shields.io/github/license/lukas-hetzenecker/home-assistant-remote.svg?style=for-the-badge
[maintenance-shield]: https://img.shields.io/badge/maintainer-lukas--hetzenecker-blue.svg?style=for-the-badge
