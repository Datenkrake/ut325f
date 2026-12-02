# 5. The app holds the meter in the target state, and degrades when it does not answer

## Status

Accepted; the degraded mode, the blind path and the batching are superseded
by [ADR 7](0007-the-meter-answers.md).  The target state itself stands.

## Context

The meter has a state of its own: the sampling interval, the temperature
unit, HOLD and the *Device Recording*.  Some of that state is wrong for the
use case - an interval of five seconds makes the graph a staircase, °F makes
the numbers mean something else, and HOLD freezes the reading.

The app used to only **read** the settings on connect.  Nothing put the
meter into the state the readings make sense in, and the user had to do it
by hand on the meter.

There is a second problem: the meter does not always answer.  The USB link
delivers its data in bursts every 3 to 30 seconds and loses bytes while it
does so, so the answer of a command arrives with the next burst - measured
delays of 3.6 s and of 10 to 30 s.  A command that is sent while the link
is stalled is lost, and the CH340 stops passing data altogether every few
minutes (see `PROTOCOL.md`).  When the meter does not answer, the
*measurement frames still come in* - the readings are the point of the app,
and they do not depend on the commands.

And the meter is quiet on purpose: it only sends a frame when the
measurement changes, so a probe that sits still is silent for minutes at a
time.  A quiet link is normal and it recovers on its own.

So the app has to do two things that pull in opposite directions: put the
meter into a known state, and keep working when it cannot.

## Decision

**The target state** (`ut325f/target.py`) is the state the app writes: the
sampling interval of one second, degrees Celsius, HOLD off, the *Device
Recording* running and the meter's **auto power off off**.  It is applied
when the link comes up (`link.enforce_state`).

The auto power off is part of it because it is what switched the meter off
while it was being measured: with the auto power off on, the meter switches
itself off after a while, and with the meter off the USB link stops passing
data.  Its setting id is `0x0008` - the ids are bit flags, one per byte of
the value block.


The target state is **not** the *known state* (`ut325f/recovery.py`).  The
known state is reached with the factory reset (`0x3b`), which is the only
way to change the settings that have no confirmed id (the measure mode, the
difference mode, the auto power off).  The factory reset stays a button in
the UI; the app never resets the meter by itself.

The order of the steps matters.  The clock comes first (it needs no
answer), then the settings are read, then HOLD, the unit and the interval
are written, and the *Device Recording* is started **last** - a meter that
ignores the commands while it records would otherwise swallow every step
before it.  The settings are read again at the end to see what took effect.

The whole sequence goes out in **one batch** and the settings are read back
once.  The meter answers a command when the next burst of the stream
arrives, so a read back after every write would cost a burst per write;
one read at the end verifies all of them at once.  For the same reason the
app waits until the link is delivering frames before it sends anything: a
command that is sent during a stall is lost.

**The blind path.**  `apply_target_state(..., verify=False)` sends the
writes without waiting for an answer.  It is used when the link goes quiet:
the writes go out, the app does not wait and the frames are expected to come
back.  The report then says "sent, not verified".
**The degraded mode.**  When the meter does not answer:

- the connect still succeeds and the cyclic read keeps running,
- the settings are marked as *unknown* - a stale value would be a lie,
- the app retries the settings read and the target state every
  `link.retry_seconds` (30 s by default) with a backoff, and stops as soon
  as it works,
- the UI shows the flag next to the link state.

The state of the meter is read in the **background**: the answer of a
command can take half a minute, and the readings must not wait for it.
The commands themselves are patient (`link.command_timeout`, 30 s by default) -
a timeout of 5 s gives up before the answer has even left the meter.

## The settings that the UI writes

The settings panel is a view of the meter, but it is also an input: the
user changes a field and applies it.  Three rules make that work.

**Only the fields the user changed are written.**  The other fields may be
a guess - when the meter does not answer, the panel shows that its state is
unknown, and a guess must not be written to the meter.

**The writes go out in one batch and the settings are read back once** -
the same way the target state does it.  A read after every write would
cost a burst of the stream per write, and a burst can take half a minute.

**A field the user is editing is not overwritten by an incoming state.**
The state arrives every few seconds, and a panel that is refreshed from it
loses the edit before it can be applied.  The panel follows the state again
when the write is through, and a *Revert* button puts the state of the
meter back into the fields.


## Consequences

- The meter is in the state the readings need, without the user touching it.
- The factory reset is never sent by the app, so the stored records and the
  settings that have no id are safe.
- A meter that does not answer costs a warning in the UI and a line in the
  log - the readings keep coming in.
- The state of the meter can be wrong for a while (the blind path writes
  without a read back).  The report says so, and the next retry verifies it.
- A settings write that does not take is reported per field, and the meter
  keeps the values it has - the panel shows them again.
- The target state is USB only.  Over Bluetooth the control is read only
  (ADR 3).

## Alternatives considered

*Put the meter into the known state on every connect.*  Rejected: the
factory reset is destructive enough (it turns the Bluetooth off and touches
the settings that have no id) to be a button and not a side effect of
connecting.

*Wait for the meter to answer before anything else.*  Rejected: the meter
does not always answer, and a connect that waits would be a connect that
never finishes.

*Give up when the meter does not answer.*  Rejected: the measurement frames
are independent of the commands, so the readings are still good.

*Reopen the port when it goes quiet.*  Rejected: the CH340 is not broken,
it has stopped.  Reopening only puts the USB link under more strain - the
user has to unplug the cable.
