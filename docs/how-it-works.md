# How it works

The remote instance does almost nothing: it answers one small page that says who it is. All the work is done by the main instance, through the websocket API every Home Assistant already has.

- [The big picture](#the-big-picture)
- [A connection, step by step](#a-connection-step-by-step)
- [The path of a state](#the-path-of-a-state)
- [The path of an action](#the-path-of-an-action)
- [When the link drops](#when-the-link-drops)
- [Under the hood](#under-the-hood)

## The big picture

```mermaid
flowchart LR
  subgraph main["Main instance"]
    M["Remote Home-Assistant<br/>one link per remote<br/>relayed entities, connection sensor"]
  end
  subgraph remote["Remote instance"]
    D["Discovery page<br/>/api/remote_homeassistant/discovery"]
    W["Websocket API<br/>/api/websocket, built in"]
    P["Camera images<br/>/api/camera_proxy"]
  end
  M -->|"1. who are you?"| D
  M <-->|"2. states and events in, actions out"| W
  M -->|"3. images, only when someone looks"| P
```

1. **Discovery**: the main instance asks the remote for its instance ID, name and version, with the access token. The ID must be the one saved at setup: if another Home Assistant answers at that address, the link stops there.
2. **Websocket**: one connection stays open, logged in with the same token. States and events come in, actions go out. A silent link is detected within 45 seconds.
3. **Cameras**: images are fetched over HTTP, one per second while a live view is open, none otherwise.

Each remote has its own link: a remote that is down does not delay Home Assistant's start, nor the other remotes.

## A connection, step by step

```mermaid
sequenceDiagram
  actor B as Browser
  participant M as Main instance
  participant R as Remote instance
  Note over M,R: 1. Discovery, before each connection
  M->>R: GET /api/remote_homeassistant/discovery (token)
  R-->>M: instance ID, name, versions, installation type
  alt 404
    Note over M: Remote Home-Assistant missing on the remote: retry in 10 s
  else 401
    Note over M: token refused: stops, asks for a new token
  else Not the saved instance ID
    Note over M: another Home Assistant answers: retry in 10 s
  end
  Note over M,R: 2. Websocket
  M->>R: open /api/websocket, send the token
  R-->>M: auth_ok
  M->>R: get_services, for the proxy actions
  M->>R: subscribe to the "Subscribed events"
  opt Only or Never uses labels or areas
    M->>R: read the entity and device registries, follow their changes
  end
  alt Remote on Home Assistant 2024.9 or later
    M->>R: subscribe_entities, with the Only / Never filter
    R-->>M: every state that passes, then only what changes
  else Older remote
    M->>R: subscribe to state_changed, then get_states
    R-->>M: every state, filtered by the main instance
  end
  M->>R: repairs/list_issues, then follow its changes
  Note over M: connected: the sensor says so once the states are in
  Note over M,R: 3. While connected
  loop
    R-->>M: state changes, subscribed events, repairs changed
    B->>M: action on a relayed entity
    M->>R: call_service
    B->>M: camera image, only while someone looks
    M->>R: GET /api/camera_proxy/camera.porch (token)
    R-->>M: image
    M-->>B: image
    B->>M: fix a remote repair, confirmed here
    M->>R: POST /api/repairs/issues/fix (admin token)
    M->>R: ping after 30 s without traffic
  end
  Note over M: no answer in 15 s or link lost:<br/>entities unavailable, back to discovery
```

## The path of a state

```mermaid
flowchart LR
  A["State on the remote<br/>switch.pump = on"] --> O{"Relayed there<br/>from this instance?"}
  O -->|"yes"| X
  O -->|"no"| B{"Only / Never"}
  B -->|"left out"| X["Not relayed"]
  B -->|"kept"| F{"Filters<br/>above / below"}
  F -->|"outlier"| X
  F -->|"kept"| P["Prefixes added<br/>switch.garage_pump<br/>Garage Pump"]
  P --> L["State on the main instance<br/>in the entity registry"]
```

From Home Assistant 2024.9 on the remote, the Only / Never step runs on the remote: what is left out never crosses the link. The above / below filters always run on the main instance.

When two instances relay each other, the remote also sends the main instance's own entities back: they are recognised by their unique ID, which holds the main instance's ID, and left out (from 4.9). A third instance relayed by the remote has another ID, and is relayed. Each step is explained in [Choosing what is relayed](filtering.md).

## The path of an action

```mermaid
sequenceDiagram
  participant A as Automation or dashboard
  participant M as Main instance
  participant R as Remote instance
  A->>M: switch.turn_on on switch.garage_pump
  Note over M: the action must exist here, see Missing components
  M->>M: keeps the entities of this remote, removes the prefix
  M->>R: call_service switch.turn_on on switch.pump
  R-->>M: done, or refused: the refusal is written to the log
  R-->>M: new state of switch.pump
  M-->>A: switch.garage_pump is on
```

The main instance does not run the action itself: it watches the actions called on it, and sends to the remote those that target its entities. That is why the action (`switch.turn_on` here) must exist on the main instance: when the remote has a domain the main instance lacks, list it under [Load component](configuration.md#missing-components). Only the entities cross the link: an area, device, label or floor targeted in the same action is one of the main instance, and is left out. `recorder` actions stay on the main instance: purging its history does not touch the remote's. Actions that target no entity go through a [proxy action](configuration.md#proxy-actions).

## When the link drops

```mermaid
stateDiagram-v2
  [*] --> connecting
  connecting --> connected : discovery, login and first states
  connecting --> reconnecting : remote unreachable
  connected --> disconnected : link lost
  disconnected --> reconnecting
  reconnecting --> connected : retried every 10 s
  connecting --> auth_invalid : token refused
  auth_invalid --> [*] : stops, asks for a new token
```

These are the states of the connection sensor of each remote: automations can watch it. While the link is down:

- relayed entities stay, `unavailable`, with their last attributes;
- actions are not sent, and not kept for later: the log says so, once per outage;
- once the link is back, every state is written again, and entities removed on the remote in the meantime go away. An entity whose new value a [filter above / below](filtering.md#ignore-outliers-filters-above--below) ignores gets back its value from before the outage. What happened during the outage is not recorded in the history.

When the remote refuses the token, the link stops trying, so that the remote does not ban the main instance, and Home Assistant asks for a new token (see [Change the address or the token](configuration.md#change-the-address-or-the-token)).

An automation that should react to an outage can watch the connection sensor, or the relayed entities becoming `unavailable`. A trigger on any state change of a relayed entity fires on the drop and on the return: add `not_from: unavailable` and `not_to: unavailable` where that matters.

## Under the hood

<details>
<summary>Commands, requests, identifiers and timers</summary>

| What | How |
|---|---|
| Remote node | Only registers the discovery page. Everything else is Home Assistant's own websocket and HTTP API |
| Websocket commands used | `auth`, `subscribe_events`, `subscribe_entities` (remote 2024.9+), `get_states` (older remote), `get_services`, `call_service`, `config/entity_registry/list_for_display` and `config/device_registry/list` (labels and areas), `config/entity_registry/get_entries` (where a camera or a state restored at the remote's start comes from), `config/label_registry/list` (label filters), `unsubscribe_events`; the options form also sends `get_states`, `config/label_registry/list` and `config/area_registry/list` |
| Discovery page | Answers `uuid` (the remote's instance ID, which survives restarts and address changes), `location_name`, `ha_version`, `installation_type` and, from 4.7, `integration_version`. Read when a remote is added (title, and the same remote cannot be added twice), when the YAML is reloaded (to find its entry), and before each connection (right instance, token still valid, versions for the diagnostics). It needs a valid token. A remote node on an older version simply leaves the newer fields out |
| HTTP requests | `GET /api/remote_homeassistant/discovery` before each connection, `GET /api/camera_proxy/<camera>` for images, both with the token |
| Relayed entities | Written as states, with an entity registry entry so they can be renamed. Unique ID: first 16 characters of the remote's instance ID, then the entity ID. Cameras are real camera entities |
| Other events | Fired on the main instance's event bus with their data and context, marked as coming from a remote |
| Label and area changes | Registries read again 2 seconds after the last change, then the subscription is renewed. A new entity waits for that read before it is relayed |
| Timers | Ping every 30 s (no answer in 15 s: link closed), retry every 10 s, 30 s for the discovery page, the connection and each command, 300 s for the full lists |
| Logs | The remote is named `remote <end of its entry ID>`; addresses and state values are left out |

</details>
