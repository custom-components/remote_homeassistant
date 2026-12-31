# What it is for, with examples

- [Use cases](#use-cases)
- [Automations](#automations)

## Use cases

| You have | What the link gives |
|---|---|
| A second home, a garage, a boat, each with its own Home Assistant | One dashboard and one set of automations for all of them. Each keeps working alone when the link is down |
| A Zigbee, Z-Wave or Bluetooth stick too far from the main server | A Raspberry Pi with Home Assistant next to the devices, its entities on the main instance |
| An integration that must stay on another machine or an older Home Assistant | The entities of that instance, without moving it |
| A test instance next to the one in use | A few real entities relayed to it. Actions on them reach the real devices: list only what you need under [Only](filtering.md#only-and-never) |
| A remote on a mobile connection | Only what you choose crosses the link: see [Data usage on a metered link](filtering.md#data-usage-on-a-metered-link) |

## Automations

A relayed entity is used as any other one. These examples have a remote named Garage, with the entity prefix `garage_`.

**Motion at the remote, light here.** `not_from` keeps the return of the link from counting as a motion:

```yaml
triggers:
  - trigger: state
    entity_id: binary_sensor.garage_motion
    to: "on"
    not_from: unavailable
actions:
  - action: light.turn_on
    target:
      entity_id: light.hallway
```

**Act on the remote, and know when it could not be done.** An action called while the link is down is not kept for later, so look at the link first. It tells that the remote was connected, not that the heater went off: for that, check the state of the switch a minute later.

```yaml
triggers:
  - trigger: time
    at: "23:00:00"
actions:
  - if:
      - condition: state
        entity_id: binary_sensor.garage_connectivity
        state: "on"
    then:
      - action: switch.turn_off
        target:
          entity_id: switch.garage_heater
    else:
      - action: persistent_notification.create
        data:
          message: The garage is not connected, its heater was not turned off.
```

**A warning when the remote is out of reach** for five minutes:

```yaml
triggers:
  - trigger: state
    entity_id: binary_sensor.garage_connectivity
    to: "off"
    for: "00:05:00"
actions:
  - action: persistent_notification.create
    data:
      message: The garage has been out of reach for 5 minutes.
```

An action that has no entity, such as a script of the remote, needs a [proxy action](configuration.md#proxy-actions).
