# Choosing what is relayed

By default, every entity of the remote is relayed. Three settings narrow it down, each a step of the options (Settings → Devices & services → Remote Home-Assistant → Configure). From 4.9, Only and Never are also asked when you add the remote:

| Step | Setting | Decides |
|---|---|---|
| 2 | [Only and Never](#only-and-never) | Which entities are relayed |
| 3 | [Filters above / below](#ignore-outliers-filters-above--below) | Which numeric values of those entities are ignored |
| 4 | [Subscribed events](#subscribed-events) | Which other events of the remote are fired on the main instance |

Saving the options reconnects the link: relayed entities are written again within seconds.

On a metered link (4G), see also [Data usage](#data-usage-on-a-metered-link).

## Only and Never

- **Only**: relay only what is listed. Leave it empty to relay everything.
- **Never**: never relay what is listed, even when Only lists it.

```mermaid
flowchart TD
  E["Entity of the remote"] --> N{"Listed under Never?"}
  N -->|yes| X["Not relayed"]
  N -->|no| O{"Only empty?"}
  O -->|yes| R["Relayed"]
  O -->|no| L{"Listed under Only?"}
  L -->|yes| R
  L -->|no| X
```

An entity is "listed" when any one of these matches it:

| Field | Matches | Example |
|---|---|---|
| Domains | Every entity of the domain | `light` |
| Integrations | Every entity of an integration of the remote, by its domain (from 4.9) | `mqtt` |
| Entities and patterns | An entity ID, or a pattern where `*` stands for any text and `?` for one character. A pattern also matches entities added later | `sensor.*_battery` |
| Labels | A label of the remote, set on the entity or on its device | `Private` |
| Areas | An area of the remote: the entity's, else its device's | `Garage` |
| Hidden entities (Never only) | Every entity hidden on the remote (from 4.9), such as the switch behind a light made with "Show as" | |

Labels need Home Assistant 2024.4 or later on the remote: with an older one, label filters match nothing, and the log says so once. A label or an area added or removed, a new entity, an entity hidden on the remote: each applies within seconds, without a reload.

Integrations and hidden entities come from the entity registry of the remote: an entity without a unique ID there is not in it, and matches neither.

### Examples

| You want | Only | Never |
|---|---|---|
| Everything except a few | (empty) | `light.attic`, label `Private` |
| Only a few | domain `climate`, `sensor.*_temperature` | (empty) |
| Only the lights, except the garage | domain `light` | area `Garage` |
| Everything both instances do not already have from the same MQTT broker | (empty) | integration `mqtt` |
| Every battery level, except the phones | `sensor.*_battery` | `sensor.*_phone_battery` |

### Where the filter runs

```mermaid
flowchart LR
  R1["Remote on 2024.9 or later<br/>filters itself"] -->|"only what passes,<br/>only what changes"| M1["Main instance"]
  R2["Older remote<br/>sends everything"] -->|"every state"| M2["Main instance<br/>filters"]
```

- **Remote on Home Assistant 2024.9 or later**: the main instance sends the filter to the remote, which sends only the entities that pass it, and only what changes in them. Less data on metered links.
- **Older remote**: the remote sends every state and the main instance filters, as before 4.8.

The diagnostics say which with `filtered_by_remote`, and count what the remote sent with `sent_by_remote`.

<details>
<summary>How the filter is sent to the remote</summary>

Home Assistant's own filter knows domains, entity IDs and patterns, not labels, areas, integrations nor hidden entities. So the main instance reads the remote's entity and device registries, and sends them as the list of entities they match. When something changes in these registries, the registries are read again 2 seconds later, once for all the changes made in between, and the subscription is renewed if they matter to the filter. An entity that appears on the remote in the meantime waits for that read before it is relayed, so one that Never matches never shows on the main instance.

When both Only and Never are set, only Only goes to the remote; Never is then applied on the main instance. The remote never sends less than what is relayed.

</details>

## Ignore outliers: filters above / below

A filter ignores a numeric state above or below a value, for example a power sensor that sometimes reports 65 535 W. The entity keeps its previous state, also after an outage.

Each filter has:

| Field | Effect |
|---|---|
| Entity ID | Which entities it applies to; `*` is allowed (`sensor.*_power`). In YAML it can be left out: the filter then applies to every relayed entity (with the unit, if one is set) |
| Unit of measurement | Only states with this unit (`W`). A state without a unit is left alone |
| Above | Ignore states above this value |
| Below | Ignore states below this value |

```mermaid
flowchart LR
  S["sensor.pc_power = 65535 W"] --> P{"Matches the entity ID<br/>and the unit?"}
  P -->|no| K["Kept"]
  P -->|yes| V{"Number above 'Above'<br/>or below 'Below'?"}
  V -->|no| K
  V -->|yes| I["Ignored: the entity<br/>keeps its previous state"]
```

Several filters can apply to the same entity: a state ignored by any of them is ignored. A state that is not a number (`on`, `unavailable`) always passes. Filters run on the main instance, after Only and Never, whatever the version of the remote.

In the form, add one filter at a time (Entity ID, then the other fields, then Submit). Untick a filter to remove it. Leave Entity ID empty and press Submit to go to the next step.

## Subscribed events

State changes always come through: that is how states arrive. Other events of the remote are fired on the main instance only when their type is listed here, such as `zwave_js_notification` or `call_service`. Automations on the main instance can then trigger on them.

- A `call_service` event is only information here: the action is not run again, on this remote or on another.
- They are fired with their data and context, marked as coming from a remote.
- A token without administrator rights only receives the events Home Assistant allows to every user. For the others, the log says `remote … does not send the … events: Unauthorized` (see [a dedicated user](configuration.md#a-dedicated-user-for-the-link)).
- Events fired during an outage are lost.

## Data usage on a metered link

On a link paid by volume, three things decide what the link costs:

| What | Costs | What you can do |
|---|---|---|
| States | Each change of each relayed entity | Relay less with [Only and Never](#only-and-never). With a remote on Home Assistant 2024.9 or later, what is not relayed never leaves the remote, except when both Only and Never are set: what Only takes in and Never leaves out still crosses the link |
| Camera images | One image per request, often 20 to 300 kB | "Seconds between camera images" in the options (step 1), or Never → domain `camera` |
| Subscribed events | Each event of the listed types | List only the events you use |

**Measure it.** Each remote has a **Data received** sensor, on the remote's device next to the connection sensor: what the link brought in since it started, the remote's messages and the camera images. It goes back to 0 when Home Assistant restarts or the remote is reloaded; its statistics (the history graph, a utility meter) give the data per day or per month. The diagnostics split it under `bytes_received`: `messages` and `camera_images`. It counts what Home Assistant received: the network adds a few percent (TLS, TCP), and your operator counts those too.

The forms cost something too: adding a remote, or opening its options, asks for the whole list of states once. The sensor counts it for the options, not when adding a remote.

**Camera images.** Set "Seconds between camera images", for example to 30: each camera then asks the remote for one image every 30 seconds at most, and in between every card and live view shows the last image again. Left empty, a live view takes one image per second and a picture card one every 10 seconds. In YAML: `camera_interval: 30`.

**Fewer updates of a chatty sensor?** Not from the main instance: by the time it could skip a change, the change has already crossed the link. Only the remote could send less, and Home Assistant's websocket API has no setting for it ([#343](https://github.com/custom-components/remote_homeassistant/issues/343)). Today, leave such sensors out (Never → `sensor.*_power`), or lower their update rate on the remote, in the integration that makes them.

## The same in YAML

```yaml
remote_homeassistant:
  instances:
  - host: 10.0.0.2
    access_token: !secret garage_token
    include:                 # Only
      domains:
      - light
      entities:
      - sensor.*_temperature
      labels:
      - relay                # label IDs of the remote
    exclude:                 # Never
      areas:
      - garage               # area IDs of the remote
      integrations:
      - mqtt
      hidden: true           # entities hidden on the remote
      entities:
      - light.attic
    filter:
    - entity_id: sensor.*_power
      unit_of_measurement: W
      above: 5000
      below: 0
    subscribe_events:
    - zwave_js_notification
```

YAML takes label and area **IDs**, not their names. An area ID ends the address of the area page on the remote; a label ID is the label name, in lower case with `_` for spaces, as it was when the label was created. All keys are in the [YAML reference](configuration.md#yaml).
