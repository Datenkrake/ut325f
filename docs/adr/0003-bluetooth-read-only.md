# 3. Bluetooth is read only

## Status

Accepted

## Context

The meter offers a Bluetooth LE service with a write characteristic next to
the notify characteristic (`ff02` of the service `ff12`).  The vendor app
writes to it - that is how it changes the settings over the air.

The meaning of the write characteristic is unknown.  The reverse engineering
of the vendor app covered the frames on the wire, not the GATT layout, and
the k3s stack notes that on the Pi the BLE link did not deliver any frames
at all.

Sending a wrong frame to a wrong characteristic could put the meter into a
state that is not documented - and the recovery from such a state (the
factory reset) is destructive enough to be worth avoiding.

## Decision

The BLE transport reads and nothing else.  `BleLink.write()` raises a
`LinkError` with a clear message.

Every write operation of the web layer - the settings, the clock, the
recording, the erase - checks the transport first.  Over BLE the endpoint
answers with a clear error ("the control is only available over USB") and
the web UI greys out the control panel and says why.

The handover between USB and BLE is a separate operation: the meter's own
Bluetooth is turned on over USB first (a factory reset turns it off), then
the BLE link is opened.  If the BLE link does not deliver a frame, the USB
link is opened again and the reason is reported.

## Consequences

- The app never puts the meter into an unknown state over the air.
- The user sees immediately that the control needs the cable.
- The vendor's GATT write format can still be investigated later - the
  protocol layer already knows the commands, only the GATT framing is
  missing.

## Alternatives considered

*Reverse engineer the write characteristic now.*  Rejected for this
iteration: the risk of an unknown state on a device that has to work is
higher than the benefit, and the USB path is fast enough for the use case.

*Fall back to "no error, the write is silently dropped".*  Rejected: a
silent no-op is worse than a clear refusal - the user would think the
setting had changed.
