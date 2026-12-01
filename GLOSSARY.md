# Glossary

The words this project uses, and what they mean.  The vocabulary of the
k3s stack is kept, so the two setups talk about the same things.

## Thermocouple meter

The UNI-T UT325F itself - a handheld 4-channel thermocouple meter.  It is
the only device this app talks to.

## Channel

One of the meter's four measurement inputs, `CH1` .. `CH4`.  A channel has
a temperature and a thermocouple status.  The channels are labelled in the
web UI; the labels are free text and default to `CH1` .. `CH4`.

## Probe

The thermocouple attached to a channel.  A channel without a probe reads
`0` and is marked as "no thermocouple" in the UI.

## Sample

One decoded measurement frame: the four channel values, the auxiliary value,
the four probe flags and the time the frame arrived.  The meter sends one
sample per second while it is measuring.

## Frame

The bytes as they travel on the wire.  A frame is `aa 55`, a length, the
payload and a checksum.  A frame carries one or more samples' worth of
payload; the measurement frame carries exactly one sample.

## Device Recording

The meter's own internal memory.  It is started with the command `0x45` and
stores one *Stored record* per sample.  Up to 80000 records fit into it.

## Stored record

One 32-byte record from the *Device Recording*: the timestamp, the four
channel values, the thermocouple types and a checksum.

## Report

The document of a download: one HTML file with the plot of the four
channels and the table of the *Stored records*.  It holds the plot library
and the data, so it opens without the app and without a network connection.

The report says in its header what it had to correct - a wrong year, a
hole in the recording - so the numbers in it can be trusted as far as they
are explained.

## Gap

A time in a download in which the meter was not measuring.  The report
breaks the line there instead of drawing it over the hole.

## App Log

The files this app writes, not the meter's memory:

- `data/samples.csv` - one row per sample,
- `data/app.log` - the events of the app,
- `data/records/` - the downloaded records.

The *App Log* and the *Device Recording* are two different things: the first
belongs to the app, the second to the meter.

## Auxiliary value

The float at the offset 45 of a measurement frame.  Its meaning is unknown -
it may be a second temperature, a battery voltage or something else.  It is
labelled `AUX` in the UI, it is off by default and it is published to MQTT
as `UT325F/aux/state/AUX`.

## Link

The transport session between the app and the meter.  There are two of them:
the USB serial link and the Bluetooth LE link.  The link owns its state
machine and reconnects on its own when the meter goes away.

## Link state

The state of a *Link*:

| state | meaning |
|---|---|
| `disconnected` | nothing is open |
| `connecting` | the transport is being opened |
| `connected` | the transport is open and frames arrive |
| `stale` | the transport is open, but no frame arrived for a while |
| `reconnecting` | the transport is being opened again |
| `error` | the last attempt failed; the reason is shown next to it |

The link state is **not** the MQTT status.  The MQTT status is `online` or
`offline` and says whether the readings are flowing to the broker.  A link
can be `stale` while the MQTT status is still `online` - the last value was
published and nobody knows yet that the meter is gone.

## Known state

The state the meter is put into when it misbehaves: HOLD off, the measure
mode "normal", the difference mode "normal", the unit degrees Celsius, the
mains frequency 50 Hz, the sampling interval one second, the meter's own
Bluetooth on and the *Device Recording* running.  It is reached with the
factory reset (`0x3b`), which keeps the *Stored records*.

## Target state

The state the app **writes** when the link comes up: the sampling interval
one second, the unit degrees Celsius, HOLD off, the *Device Recording*
running and the meter's *auto power off* off.  It only uses the settings
that have a confirmed id, so it never resets the meter and never touches
the *Stored records*.

The *target state* is not the *known state*: the known state needs the
factory reset, because the measure mode and the difference mode have no
setting id.  The app only writes the target state - the factory reset
stays a button.

## Auto power off

The meter's own switch-off timer.  With it on, the meter switches itself
off after a while - and with the meter off, the USB link stops passing
data.  The app switches it off, so the meter stays alive while it is being
measured.

## Degraded

The meter does not answer.  The *cyclic read* keeps running - the
measurement frames do not depend on the commands - but the *settings* of the
meter are unknown, and the app says so instead of showing a stale value.
The app retries in the background until the meter answers.

## Blind path

Writing the *target state* without waiting for an answer.  The writes go
out, the app does not know whether the meter took them, and the report says
"sent, not verified".  It is what a quiet meter gets.

## Thermometer

Not used.  The meter is a *thermocouple meter*; it measures with
thermocouples, not with a thermometer.

## Celsius

The unit every published value is in.  The meter can be set to degrees
Fahrenheit or Kelvin; the MQTT values are always converted to Celsius, and
the unit the meter is set to is published separately as
`UT325F/unit/state`.
