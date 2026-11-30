# 4. The MQTT layout of the k3s stack is kept

## Status

Accepted

## Context

The k3s stack already publishes the UT325F to MQTT.  Its Home Assistant
entities and its Grafana dashboard read those topics:

```
UT325F/temperature/state/CH1   the channel temperatures
UT325F/aux/state/AUX           the auxiliary value
UT325F/probe/state/CH1..CH4    the probe flags
UT325F/status                  online / offline
```

The stack runs on a Raspberry Pi that reads the meter over Bluetooth; this
app runs on the workstation that has the meter on USB.  Both publish the
same meter.

The topics are not namespaced by the source of the data, so if both stacks
publish at the same time they would fight over the same retained topics.

## Decision

This app publishes the same topics, with the same payload format: the
values are bare numbers with three decimals (`21.250`), the flags are `1`
and `0`, the status is `online` or `offline`.  Everything is QoS 1 and
retained.

Two topics are added, because this app knows more than the k3s stack:

- `UT325F/unit/state` - the unit the meter is set to,
- `UT325F/link/state` - the link state as JSON.

The values are always published in **Celsius**, whatever unit the meter is
set to.  The unit is published separately, so a consumer knows what the
meter's display shows.

Publishing is **off** until it is switched on explicitly, in `config.toml`
or with `--mqtt`.  The "Test connection" button in the web UI checks the
broker without changing anything.

The publisher keeps the behaviour of the k3s stack: a value is only
published when it moved by more than the threshold (0.05 °C) or when the
heartbeat (60 s) is due, and never more often than every 10 s.

## Consequences

- The Home Assistant entities and the Grafana dashboard keep working - they
  do not have to be changed.
- Only one of the two stacks should publish to the same broker at the same
  time; the topics are not namespaced.
- The MQTT publisher never fails the device path: a broker that is not
  reachable only produces a warning in the app log.

## Alternatives considered

*Publish the temperatures in the unit of the meter.*  Rejected: the
existing entities expect Celsius, and a consumer would have to know the
unit to interpret the number.

*Use a separate prefix, e.g. `UT325F-USB`.*  Rejected: the entities and
the dashboard would have to be changed, and the plan asked for the existing
consumers to keep working.
