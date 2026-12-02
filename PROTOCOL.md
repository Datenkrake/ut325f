# UNI-T UT325F protocol notes

Reverse-engineered from the vendor's own Windows app (`UT325F release.exe`,
extracted with innoextract) plus live captures from the hardware.

## Hardware

- 4-channel thermocouple meter (K/J types), internal recording memory,
  USB-serial link + Bluetooth LE.
- USB: CH340 (`1a86:7523`), node `/dev/ttyUSB0`,
  `/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0`.
- BLE: the meter advertises itself as `UT325F <serial>`, so it is found by
  the prefix of that name.  Every unit has its own Bluetooth address, so
  none is hard coded anywhere in this repository.
  The meter serves **one** BLE central at a time.

## Transport (USB serial)

| setting | value |
|---|---|
| baud | 115200 |
| data bits | 8 |
| parity | none |
| stop bits | 1 |
| flow control | none |
| tty mode | **raw** - the local flags too (`-icanon -echo -isig -iexten`) |

### The tty was in line mode - most of the "link" findings below are wrong (2026-12-02)

`open_serial` set the input, output and control flags of the port, but
**not the local flags**.  A serial node starts in canonical (line) mode
with echo (`stty -a` on a freshly plugged CH340: `isig icanon iexten echo`),
and the termios state outlives the file descriptor.  So the port was read
in line mode:

* the kernel holds the bytes back until a `0x0a` byte comes by - the
  "bursts every 3 to 30 seconds" and the "silent link",
* the line buffer overflows at 4095 bytes and the rest is dropped, and the
  editing characters are eaten (`0x7f` erases a byte, `0x15` the whole
  line, `0x17` a word, `0x04`, `0x03`, `0x1a`, `0x1c` vanish) - the
  "corrupt frames",
* every byte is **echoed back to the meter** - a stream of garbage on the
  meter's command input,
* the answers sit in the line buffer with the frames - the "answers that
  come seconds later or never".

Measured on 2026-12-02, 12:25, the meter in the fast state (2.8 Hz), the
same port, 25 s each:

```
line mode (echo off):   0 bytes
raw mode:            3136 bytes, 56 frames, 0 corrupt, the longest gap 0.36 s
```

and the commands, raw, five rounds of `0x30`, `0x35`, `0x33`:

```
15 of 15 answered, each after 0.16 .. 0.37 s (with the next frame), 0 corrupt
```

So the meter **does** answer in the fast state, the CH340 does not lose
bytes and does not deliver in bursts.  The sections below that are about
bursts, lost bytes, late answers, "the fast state and the commands do not go
together" and the stalled CH340 were measured through the line-mode tty and
have to be read with that in mind.  What still stands: the auto power off
switches the meter off, the node is renamed on a replug.

To be measured again in raw mode: "the meter only sends on change" and "the
meter sleeps".  A steady reading gives identical frames, and when those
hold no `0x0a` byte the line-mode tty delivers *nothing* - touching the
probe changes the bytes until one of them is `0x0a`, and everything comes
out at once.  That is exactly what was seen, so both may be artifacts too.
The same goes for the interval 0 stopping the meter.

### The meter only sends when the value changes (2026-12-01)

The meter does not push a frame every second.  It sends a frame when the
measurement changes - so a probe that sits still is silent for minutes at a
time.  Measured with the app on the meter (2026-12-01, 00:45 to 00:57):

```
00:45  113 frames, ch1 22.253 .. 22.435
00:46    9 frames, ch1 22.336 .. 22.368
00:47   28 frames, ch1 22.327 .. 22.419
00:48    0 frames          <- the probe was steady
00:49    0 frames
00:50    0 frames
00:51    0 frames
00:52    0 frames
00:53   79 frames, ch1 22.486 .. 22.610   <- the probe was touched
```

Touching the probe brings the frames back within a second.  **A quiet link
is therefore normal** and it is not a sign of a broken cable.

Two consequences for the app:

* the stale threshold is 60 seconds, not 15 - a steady reading is quiet for
  minutes,
* the link recovers on its own when the frames come back: the state goes
  back to *connected* by itself.

The commands are not affected: the meter answers them whatever the
measurement does.

### The fast reporting state (2026-12-02)

The meter can report **2.8 frames a second** - that is the rate in the
screenshot of the README.  Measured on the wire (2026-12-02, 08:55, the app
stopped, 15 s of raw bytes):

```
149 B/s, 40 sync markers, 37 frames of 52 bytes -> 2.7 Hz
```

The frames arrive one by one, 0.36 s apart.  That is the **timing
measurement mode** of the manual: *"Short press [MAX] to enable the timing
measurement mode.  'MAX' will appear on the screen, indicating that it is in
the continuous timing state."*  In that mode the meter measures
continuously and reports every change.

**There is no command for it.**  It is a state of the meter, not a setting:
the mode has to be entered with the button on the meter, and the app cannot
switch it.  The rate that the meter shows in the normal mode is the
sampling interval (one frame per second), so the fast state is the only way
to a dense graph.

The mode has one visible side effect that the app can use: *"The Bluetooth
cannot be turned on when it is in the timing mode."*  A meter whose
Bluetooth can be switched on is therefore not in the timing mode.

**The fast state and the commands do not go together.**  Measured on
2026-12-02, 09:27 to 09:42, with the meter in the timing mode:

* the meter pushes the frames - 8.9 Hz and 16.3 Hz while the measurement
  changed, 0 Hz when it was steady, and the rate follows the *changes*, not
  a clock,
* the answers to the commands do not arrive at all - not the record count
  (`0x33`), not the device info (`0x30`), not the settings (`0x35`): the
  byte level shows **not a single byte** coming back, so it is not the link
  that eats the answer.

So while the meter measures continuously it does not answer, and the app
cannot read the settings, cannot count the records and cannot download.
A long press on MAX leaves the timing mode, and the meter answers again.

### Asleep and stalled are two different things (2026-12-02)

A meter that does not talk is either **asleep** or **stalled**, and the two
are told apart by what the meter itself does - not by what comes over the
wire:

| | asleep | stalled |
|---|---|---|
| the display | shows the reading | dark |
| the buttons | work | do nothing, not even the backlight |
| the cause | the measurement does not change | the meter switched itself off (auto power off) |
| a command | is **queued** and answered when the meter wakes | is **lost** in the CH340 |
| the cure | touch the probe | switch the meter on and replug the cable |

Measured on 2026-12-02, 09:49: the frames came back **0.4 s after the probe
was touched**, and six seconds later the app read the settings ("the meter
is in the target state") - the command it had sent while the meter slept
was answered when it woke up.

So a command that is sent to a sleeping meter is not lost.  Only a command
that is sent during a stall is.

### The interval of 00:00:00 stops the meter (2026-12-02)

The manual says: *"When the interval is 00:00:00, the auto recording
function will be disabled and turn into manual recording."*  On this meter
the consequence is worse: the app wrote the interval 0 at 20:55:19
(2026-12-01), the meter took it, and **it stopped reporting right away** -
no frames, no answers, not even to the device info.  The app refuses an
interval below one second now.

### The node has to be looked up again (2026-12-02)

The meter re-enumerates when the cable is plugged in again, and the node
then has another name (`/dev/ttyUSB0` becomes `/dev/ttyUSB1`).  A node that
was looked up once is a dead end after that: the app keeps writing to a
device that is not there (`[Errno 5] Input/output error`) until the user
switches the transport.  The link therefore looks the node up **every time
it opens the port**, not only when it is built.

### The meter sleeps (2026-12-01)

The meter does not talk while nothing happens.  It sends its measurement
frames when the measurement changes, and it answers the commands when it is
awake - the answers travel with the frames.  A key press or a change of the
measurement wakes it up:

```
+ 0.7 s  ANSWER type 0x05  00 00 00 3c      <- the record count
+ 0.7 s  a measurement frame
```

and without anything happening:

```
02:06:37  still waiting for the record count
02:06:41  still waiting for the record count
02:06:45  still waiting for the record count
02:06:49  the meter holds 60 record(s)        <- after the probe was touched
```

So a command has to be sent again and again until the meter is awake.
The app does that for the download (`ut325f/records.py`).

### The auto power off switches the meter off (2026-12-01)

The meter has an auto power off, and it was **on**: byte 4 of the settings
answer is `01`.  With it on, the meter switches itself off after a while -
and with the meter off, the USB link stops passing data.  That is the
reason the meter kept switching itself off while it was connected.

The manual says it all: *"The product will shut down automatically if no
button press occurs for 10 minutes."*  Every key press resets that timer -
which is also why the meter came back to life when a button was pressed
after the link had gone quiet.

The setting has an id after all - the ids are bit flags, one per byte of
the value block, and the one for the auto power off is the bit of the
third byte:

```
43 00 08 00 00 00 00 00 00 00 00 00 00 00 00 00
```

Written against the hardware: the answer changed from
`06 01 00 00 01 ...` to `06 01 00 00 00 ...` - byte 4, the auto power off,
went from `01` to `00`.

The app now writes it as part of the *target state*: the meter must not
switch itself off while it is being measured.

### The frames come in bursts (2026-11-30)

The meter measures on its own and sends a frame per sampling interval, but
the frames do **not** arrive one per interval: they pile up in the buffer
of the USB link and come out in packets.  Measured on the wire:

```
1796066923.290  343 bytes      (six frames)
1796066925.110  260 bytes      (four frames)
1796066925.473   36 bytes      (one frame)
1796066925.839   82 bytes      (one frame)
1796066926.568  111 bytes      (two frames)
```

The average is right - 1.13 frames per second with an interval of 1 s -
but the gaps between the packets are not even.  A reader that takes the
time of the *arrival* puts a whole burst on one point of the graph, so the
frames of a burst have to be given the times the meter made them: one
interval apart, ending with the frame that arrived now.

### The link delivers in bursts and loses bytes (2026-11-30)

The bursts are not a detail of the graph - they decide whether a command is
answered at all.  What was measured on the wire:

- **The CH340 hands the data over in bursts, every 3 to 30 seconds.**  The
  meter pushes its frames every second, but the host sees them in packets:
  19 frames (1064 bytes) arrived in one go.
- **A burst loses bytes.**  The buffer of the CH340 is 64 bytes; when the
  meter empties its backlog into it, the frames that do not fit come out
  with a broken checksum.  Measured: 1 to 8 corrupt frames per burst.  The
  app drops them and counts them (`FrameBuffer.bad_frames`, reported in the
  link state).
- **The answer to a command comes with the next burst.**  The meter
  answers the command right away, but the answer is delivered together with
  the measurement frames - measured delays of 3.6 s and of 10 to 30 s.
- **A command that is sent while the link is stalled is lost.**  The meter
  never sees it, so it never answers it.

The commands that show it:

```
$ python3 tools/spike_latency.py 30 120
--- the command was sent at 22:04:48
  +  3.59 s  measurement frame 1
  +  3.59 s  measurement frame 10
  +  3.59 s  ANSWER type 0x00  55 54 33 32 35 46 ...
  19 frame(s), 1 answer(s), 8 corrupt frame(s)
```

```
$ python3 tools/spike_pulse.py 30 10 10
  round  1 at 21:27:25: 617 byte(s), 8 frame(s), 1 answer(s)
  round  2 at 21:27:35: 0 byte(s), 0 frame(s), 0 answer(s)   <- the link stalled
  round  3 at 21:27:45: 646 byte(s), 11 frame(s), 0 answer(s)
  round  4 at 21:27:55: 1541 byte(s), 27 frame(s), 1 answer(s)
```

**This is why the app log was full of "the meter did not answer within
5.0 s".**  The meter did answer - the answer was on its way, but the link
delivered it seconds later, and the app had given up.  The app now waits
for the burst (`link.command_timeout`, 30 s by default), sends the commands
of a step together instead of one after the other, and sends them only when
the link is delivering frames.

### The CH340 stops passing data (2026-11-30)

The CH340 in the meter stops passing data after a while.  The meter shows
its readings, the node `/dev/ttyUSB0` is there and the port opens - but
**not a single byte comes through**, in either direction.  Sending a
command does not help either.

Unplugging the USB cable and plugging it in again fixes it every time, and
the meter streams again right away.

**The cause is the meter itself.**  When it switches itself off (the
*auto power off*, ten minutes without a button press), the CH340 in it
stops passing data - and it stays that way until the cable is replugged
*and* the meter is switched on again.  The replug alone is not enough: the
meter has to be awake as well.

The stop has **nothing to do with the commands**: the app was connected
over USB from 19:19 to 20:29 on 2026-11-30 and the link was silent from
19:46 to 20:29 - 43 minutes without a single command being sent.  The
commands only decide *whether the answer is noticed*: a command that is
sent during a stall is lost.

This is why the app does not tear the port down and open it again when the
link goes quiet: the port is not broken, the CH340 has stopped, and
reopening it only puts the USB link under more strain.  The app tells the
user to unplug the cable instead - and to switch the meter on, if it is
off.

### The download fails while the link is silent (2026-12-02)

Every download failure of 2026-12-02 (08:35 to 08:50) has the same cause:
the meter did not answer **at all** - not the record count (`0x33`), not
the device info (`0x30`), not the settings (`0x35`).  The download code was
not the problem: it brings the records of a meter that answers (39 of 39
records with a good checksum on 2026-12-01, 13:11).

A silent meter is therefore the thing to fix first - and the way to see
whether it is silent is the byte level, not the app: a frame that does not
survive the checksum is invisible to the app, so "no frame" and "the meter
said nothing" look the same there.

## Frame format (56 bytes, once per second, unsolicited)

The meter pushes measurement frames on its own; nothing has to be sent.

| offset | size | type | meaning |
|---|---|---|---|
| 0 | 2 | bytes | sync `aa 55` |
| 2 | 2 | uint16 BE | number of bytes that follow this field (52) |
| 4 | 1 | byte | frame type; `0x01` = measurement |
| 5 | 4 | float32 LE | channel 1 temperature |
| 9 | 4 | float32 LE | channel 2 temperature |
| 13 | 4 | float32 LE | channel 3 temperature |
| 17 | 4 | float32 LE | channel 4 temperature |
| 21 | 4 | bytes | per-channel status; `00` for a live channel, `30` (`'0'`) for a channel with no thermocouple attached |
| 25 | 16 | float32 LE ×4 | the same four channel values again |
| 41 | 4 | bytes | status of the repeated group |
| 45 | 4 | float32 LE | auxiliary value (differs from channel 1) |
| 49 | 5 | bytes | reserved / zero |
| 54 | 2 | uint16 BE | checksum: `(sum of bytes[0:54]) & 0xffff` |

The checksum was verified against every frame of every capture taken
(`sum(bytes[0:54]) & 0xffff` matches bytes 54..55 in all frames).

The device display read 21.2 °C on channel 1 while the stream showed
21.1-21.4 °C on channel 1 and constant values on channels 2-4 (no probes
attached), which is consistent with the layout above: channels 2-4 carried
status byte `30` and frozen values.

## Requests

The meter also answers commands. A request uses the same framing; byte 4
is the command byte, and the answer repeats the framing with byte 4
holding the response type.

| offset | size | type | meaning |
|---|---|---|---|
| 0 | 2 | bytes | sync `aa 55` |
| 2 | 2 | uint16 BE | number of bytes that follow this field |
| 4 | 1 | byte | command (request) / response type (answer) |
| 5 | n | bytes | command arguments / response payload |
| 4+n | 2 | uint16 BE | checksum: `(sum of bytes[0:4+n]) & 0xffff` |

The checksum is a plain 16-bit sum over everything that precedes it, sync
bytes and length field included. It was verified on every frame of every
capture.

Commands found in the Windows app; `0x30`, `0x32`, `0x33`, `0x35`, `0x3b`,
`0x43` and `0x45` were also confirmed on the hardware:

| command | arguments | answer | meaning |
|---|---|---|---|
| `0x30` | none | type `0x00` | device info: 20-byte name, firmware major, firmware minor |
| `0x31` | 6 bytes: year-2000, month, day, hour, minute, second | | set the device clock |
| `0x32` | start block, block count (uint16 BE each) | type `0x02` | **read stored records** |
| `0x33` | none | type `0x05` | number of stored records (uint32 BE) |
| `0x34` | none | | **erase all stored records** - destructive |
| `0x35` | none | type `0x06` | read the device settings (16 bytes) |
| `0x37` | none | type `0x06` | read the device settings (same as `0x35`) |
| `0x3b` | none | | **reset the settings to factory default** - and it erases the stored records (see below) |
| `0x42` | 1 byte (`0x24`) | type `0x04` | unknown, part of the app's flash-read flow |
| `0x43` | setting id (uint16 BE), 13-byte value block | | set a device setting |
| `0x44` | bitmask (uint16 BE), 8-byte block | | set a channel value (type / offset) |
| `0x45` | 1 byte: `01` = start recording, `00` = stop | | start/stop the recording |

The vendor app opens the port with `0x30`, `0x31`, `0x35`, `0x37` in that
order.

### The year byte (command `0x31`)

The year of the set-clock command is the **offset from 2000**, exactly like
the year byte of a stored record: 2026 is sent as `0x1a` (26).

The meter **keeps the byte it is given** - it does not convert it.  Two
captures prove it:

- 2026-11-28: the clock was set with the byte `0x1a`, and the records the
  meter stored that day carry `0x1a` in the year byte (offset 10) as well.
- 2026-12-01: the app wrote the byte `0x4a` (74, the assumption that the
  meter wanted `year - 2000 + 0x30`), and every record the meter stored
  carries `0x4a` unchanged - the meter did not turn it into 26.

So the two tables - the command `0x31` above and the record layout below -
use the same convention, and the decoder reads the record byte as
`year = byte + 2000`.

### Setting ids (command `0x43`)

The 13-byte value block carries the setting; the byte that matters depends on
the id.

The ids are **bit flags, one per byte of the value block**: the first byte
is `0x0001`, the second `0x0002`, the third `0x0004` and so on.  The
interval takes `0x0020` for its four bytes.  Every id that was confirmed
against the hardware fits that pattern.

| id | value | meaning |
|---|---|---|
| `0x0002` | block[1] | HOLD on/off |
| `0x0004` | block[2] | Bluetooth on/off |
| `0x0008` | block[3] | the auto power off on/off |
| `0x0020` | block[5..9], uint32 BE | storage / sampling interval in seconds |
| `0x0040` | block[9] | measure mode (0 = max, 1 = min, 2 = normal, 3 = avg) |
| `0x0080` | block[10] | temperature unit (0 = °C, 1 = °F, 2 = K) |
| `0x0100` | block[11] | difference mode (0 = normal, 1 = T1, 2 = T2, 3 = T3, 4 = T4) |
| `0x0200` | block[12] | mains frequency (0 = 50 Hz, 1 = 60 Hz) |

Setting the interval to one second:

    43 00 20 00 00 00 00 00 00 00 00 01 00 00 00 00

Switching the auto power off off:

    43 00 08 00 00 00 00 00 00 00 00 00 00 00 00 00

### Settings payload (response type `0x06`, 17 bytes)

| offset | meaning |
|---|---|
| 1 | unused |
| 2 | HOLD on/off |
| 3 | Bluetooth on/off |
| 4 | auto power off on/off |
| 5..8 | unused |
| 9 | storage interval in seconds |
| 10 | measure mode |
| 11 | temperature unit |
| 12 | difference mode |
| 13 | mains frequency |
| 14..16 | unused |

Note that a **factory reset (`0x3b`) turns the meter's Bluetooth off**, so
`0x43 00 04 00 00 01 00 00 00 00 00 00 00 00 00 00` has to be sent
afterwards to get BLE back.

### The timing measurement mode (2026-12-01)

The manual describes a **timing measurement mode**: *"Short press [MAX] to
enable the timing measurement mode. 'MAX' will appear on the screen,
indicating that it is in the continuous timing state... Press [MAX] to step
through MAX/MIN/AVG. **Long press the button to exit the timing measurement
mode.**"*

In that mode the meter only reports what changes - and a falling value
changes nothing, so nothing is transmitted.  The mode is a state of the
meter, not a setting: the settings answer still shows byte 10 = `00`
after the timing mode was left.  The mode has to be left with the button
on the meter; there is no command for it.

### The record download does not answer (2026-12-01, closed)

The meter answers the record count (`0x33`), but the download (`0x32`) was
ignored - in every shape of the command that was tried:

```
32 00 00 00 01     (the command from the capture of 2026-11-28)
32 00 00 00 02     (two blocks)
32 00 00 00 3c     (the record count)
32 00 00 00 01 01  (with a flag byte)
```

The capture in `tests/capture_records.bin` shows the meter answering the
command `32 00 00 00 01` with a progress frame, one record block and a
finished frame - so it worked on 2026-11-28.  It did not work on
2026-12-01, after the app had sent the factory reset (`0x3b`) several
times.

What was measured on 2026-12-01:

- the meter answers `0x30`, `0x35`, `0x37` and `0x33` - only `0x32` is
  ignored,
- the record count is stuck at 60 and does not grow, not even with the
  *Device Recording* running (`0x45 01`): the meter stores nothing any
  more,
- erasing the records (`0x34`) changed nothing,
- the `0x42 0x24` "flash read flow" of the Windows app changes nothing.

So the record memory of this meter is in a state where it neither stores
nor hands out records.  The most likely cause is the factory reset: the
4439 records of 2026-11-30 were gone after the resets, so the reset does
**not** keep the stored records - it erases them, and it seems to leave
the record pointer behind.

The transfer itself is not the problem: the app waits for the **next**
frame with the full timeout (it used to wait for the whole transfer, which
timed out in the middle of a download of a meter with thousands of
records), the blocks that the USB link lost are asked for again - every
block carries the index it starts at, so a gap is noticed - and the
questions are asked again while the meter sleeps.

What is still open: why the meter ignores `0x32` on this meter.  The
manual says the stored data is read with the PC software, so the command
has to exist.  The "USB communication" entry of the meter's menu was on
(the USB symbol is on the display).

#### The byte level settles it: the meter does answer (2026-12-01)

The "the meter ignores `0x32`" conclusion above was **wrong**.  It came
from the app, which only ever saw *frames*: a frame that does not survive
the checksum is invisible to it, so "no frame" and "the meter said
nothing" look the same.

The raw bytes tell the two apart.  Dumping every byte that comes back
after `32 00 00 00 01` shows that the meter does answer - with the
progress frame, the record block and the finished frame of the capture of
2026-11-28:

```
aa 55 00 08 03 00 01 00 01 03 01 0f      progress
aa 55 04 05 02 00 00 <1024 bytes> <2>     record block 0
aa 55 00 03 04 01 06                     finished
```

The record block frame is complete: its length is right, its checksum is
right and all 32 of its records have a good checksum of their own.

So the meter was never ignoring `0x32`.  What the app saw was the USB
link destroying the answer (see the next section), and the frames that
survived were too few to notice.

Two things came out of the byte level:

- the answer arrives in **bursts**, and a burst of several blocks does
  not survive the link - so the download asks for one block at a time,
- the meter fills the last block up to its full size (see above), so the
  records past the count are dropped.

With both, the download works: 39 of 39 records with a good checksum from
a meter that holds 39 records.

The "the record count is stuck" is explained too.  The meter **does** store
records: the 39 it holds carry the timestamps of three bursts on
2026-12-01 (02:38, 02:40 and 10:42), and inside a burst the values change
from record to record.  A burst is written when the measurement changes -
a probe that sits still does not make the count grow.  That is why the
count looked stuck: nothing moved the probe while it was watched.

### The answers are lost in the bursts (2026-12-01)

The USB link drops bytes when the meter sends a lot at once, and a frame
that follows a lost byte does not survive the checksum.  The frames that
are lost take the answers with them - the answer to a command is the next
frame after the loss, and it is gone.

The app saw this on 2026-12-01, 02:30: the meter streamed at 18 Hz, 17
frames were corrupt, and the answer to the settings read and to the record
count were both lost:

```
02:30:57 WARNING the meter did not answer the settings
02:31:57 ERROR   the download failed: the meter did not answer the command 0x33 within 30.0 s
```

So every command has to be asked again - the app does that now.

### The settings answer of the hardware (2026-11-30)

The answer of `0x35` on a meter with the default settings, byte by byte:

```
06 01 00 00 01 00 00 00 00 01 00 00 00 00 05 01 01
```

The first byte is the response type, so the settings themselves are
`01 00 00 01 00 00 00 00 01 00 00 00 00 05 01 01`.  Read with the table
above:

| offset | value | meaning |
|---|---|---|
| 1 | `01` | **not zero** - the table calls it unused, but the meter sets it |
| 2 | `00` | HOLD off |
| 3 | `00` | the meter's Bluetooth off |
| 4 | `01` | the auto power off on |
| 5..8 | `00 00 00 00` | unused |
| 9 | `01` | the storage interval is 1 s |
| 10 | `00` | the measure mode "max" |
| 11 | `00` | the unit is °C |
| 12 | `00` | the difference mode "normal" |
| 13 | `00` | the mains frequency 50 Hz |
| 14..16 | `05 01 01` | **not zero** - the table calls them unused |

Two of the "unused" fields are not zero.  Offset 1 and the three bytes at
14..16 are therefore *not* unused - their meaning is still unknown.  The
interval is confirmed at offset 9: it reads back as 1 while the meter was
set to one second.

A second reading of the same meter, taken with `tools/spike_read_settings.py`
after the app had put it into the target state, differs in one byte:

```
06 01 00 00 01 00 00 00 00 01 00 00 00 00 05 01 00
```

Byte 16 was `01` before and is `00` now.  What it means is still unknown -
the recording was started and stopped in between, so it may be the state of
the *Device Recording*.

### The interval of the value block (confirmed 2026-11-30)

The `0x43` example in this document writes the interval as a uint32 at
`block[5..9]`, and the byte example puts the value 1 at `block[8]`.  Both
are the same block: a uint32 of 1 at `block[5..9]` has its low byte at
`block[8]`, and every value below 256 gives the same 13 bytes under both
readings.  So the write is unambiguous for the interval the app uses.

The **read** side was confirmed against the hardware with
`tools/spike_settings_map.py`: writing the value 2 into `block[8]` of the
interval setting changed exactly one byte of the `0x35` answer:

```
=== interval (id 0x0020) ===
  block[ 8] = 2 -> changed answer bytes [9]
    answer[ 9]: 0x01 -> 0x02
```

So the interval is written at `block[8]` (the low byte of the uint32 at
`block[5..9]`) and it is read at answer byte 9.  The app reads the uint32
at answer bytes 6..9, which gives the same number: the bytes 6..8 are zero
in both readings of the layout.

The other settings were not confirmed on the hardware - the link stopped
passing data in the middle of the spike.  Their offsets come from the table
above and are consistent with the answer (the field of the answer is one
byte after its block byte).

## Stored records

The meter keeps record groups in its internal memory and the Windows app
downloads them with command `0x32`.

    request   32 <start block:uint16 BE> <block count:uint16 BE>

One block holds 32 records. The meter answers with one frame per block,
type `0x02`:

| offset | size | type | meaning |
|---|---|---|---|
| 0 | 1 | byte | response type `0x02` |
| 1 | 2 | uint16 BE | index of this block |
| 3 | 1024 | bytes | 32 records of 32 bytes |

During the transfer the meter also sends type `0x03` (progress: maximum
and current block, uint16 BE each) and type `0x04` (finished).

The number of stored records is asked for with command `0x33`; the answer
is type `0x05` with a uint32 big endian count in payload bytes 1..4. The
app turns the count into blocks with `ceil(count / 32)` and never asks for
more than 2500 blocks (80000 records) in one request.

### Ask for one block per command

A block frame is 1033 bytes, and the USB link drops bytes when it has to
carry a lot of them at once (see below). So the download asks for **one
block per command**: a burst of one block is 1033 bytes and survives, a
burst of many blocks does not.

The block that is missing is asked for again - every block carries the
index it starts at, so a gap is noticed.

### The last block is padded (2026-12-01)

The meter fills the last block up to its full size, even when the record
count does not fill it.  A meter with 39 records answers the second block
with 32 records: the first 7 are real, the other 25 are `ff` padding
without a valid checksum.

So the record count is what says how many records are real, and the
records past it are dropped - otherwise the download of a meter with 39
records would hand out 64, a quarter of them padding.

A block that carries fewer than 32 records is decoded as well: a meter
that answers with a short last block is not an error.

### Record layout (32 bytes)

| offset | size | type | meaning |
|---|---|---|---|
| 0 | 2 | uint16 LE | checksum: `(sum(bytes[2:32]) - 0x55ab) & 0xffff` |
| 2 | 4 | bytes | thermocouple type code per channel |
| 6 | 4 | bytes | decimal places per channel |
| 10 | 1 | byte | year - 2000 |
| 11 | 1 | byte | month |
| 12 | 1 | byte | day |
| 13 | 1 | byte | hour |
| 14 | 1 | byte | minute |
| 15 | 1 | byte | second |
| 16 | 16 | float32 LE ×4 | channel 1..4 temperatures |

Thermocouple type codes: `0`=K, `1`=J, `2`=T, `3`=E, `4`=R, `5`=S, `6`=N,
`7`=B.

Checked against the capture of 2026-11-28 (block 0): all 32 record
checksums correct, timestamps one second apart from 15:45:27 to 15:45:58,
channels 1-2 ramping 50.1 → 65.7 °C while channels 3-4 stayed constant,
all four channels type K.

The record carries the **same year byte the clock was set with** - the
meter stores it verbatim, it does not convert it (see *The year byte*
above).  The capture of 2026-12-01 therefore holds the byte `0x4a` in every
record, which decodes to the year 2074; the byte was wrong because the app
wrote it wrong, and the meter only repeated the mistake faithfully.

## BLE

Same 56-byte frames, delivered as notifications on characteristic
`ff02` (handle 0x0012) of service `ff12`.

GATT services and characteristics:

| uuid | handle | flags | notes |
|---|---|---|---|
| `ff12` service | | | vendor service |
| `ff01` | 0x000f | write-no-response | 1-byte writes accepted |
| `ff02` | 0x0012 | notify | measurement frames arrive here |
| `ff03` | 0x0016 | read, write | 1-byte writes accepted |
| `ff04` | 0x0019 | read, write | 2-byte writes accepted |
| `ff05` | 0x001c | read, write | rejects writes |
| `ff06` | 0x001f | read, write | 1-byte writes accepted |
| `ff07` | 0x0022 | read, write | 1-byte writes accepted |
| `ff08` | 0x0025 | read, write | 2-byte writes accepted |
| `ff09` | 0x0028 | read, write | 1-byte writes accepted |
| `ff0a` | 0x002b | read, write | 1-byte writes accepted |
| `ff0b` | 0x002e | read, write | 1-byte writes accepted |
| `fff0` | 0x0031 | write | 1-byte writes accepted |
| `fff1` | 0x0034 | write | 1-byte writes accepted |
| `d0ff-3c17-d293-8e48-14fe2e4da212` service | | | Realtek-style vendor service |
| `ffd1` | 0x004b | write-no-response | writes fail while the meter streams |
| `ffd2` | 0x004d | read | read fails |
| `ffd3` | 0x004f | read | read fails |
| `ffd4` | 0x0051 | read | read fails |
| `ffd5` | 0x0053 | read | read fails |
| `ffd8` | 0x0055 | write-no-response | writes fail |
| `fff1` | 0x0057 | read | 5 bytes |
| `fff2` | 0x0059 | write | 5-byte writes accepted |
| `ffe0` | 0x005b | read | read fails |

Subscribing is done with `org.bluez.GattCharacteristic1.StartNotify`; writing
the CCCD descriptor directly is rejected with `NotPermitted`, and setting the
`Notify` property fails with `UnknownProperty` on this BlueZ version.

Writes to `ff01`/`ff03` with a single byte make the meter answer with a burst
of small notifications instead of (or interleaved with) the measurement
frames; each answer fragment ends with `0xfe` (more to come) or `0xff` (end).
The meaning of those commands is still unknown - see below.

The meter only pushes the measurement frames over BLE when its Bluetooth
setting is on (settings byte 3). A factory reset turns it off.

## Recovering from a stuck display

The meter can end up showing a clock badge and a difference mode instead of
live readings, and stop pushing frames. The vendor app recovers with the
settings reset:

    0x3b      reset the settings

**The reset erases the stored records.**  The 4439 records that the meter
had on 2026-11-30 were gone after the app had sent the reset a few times
(the count was 0 right after a reset on 2026-12-01).  The documentation of
the Windows app says the reset keeps them - it does not.  On this meter
the reset also left the record memory behind: afterwards the meter stored
no new records and ignored the download command (see above).

After the reset the settings come back with HOLD off, difference mode normal,
measure mode normal and the interval intact; the Bluetooth setting has to be
turned back on:

    0x43 00 04 00 00 01 00 00 00 00 00 00 00 00 00 00   bluetooth on
    0x43 00 20 00 00 00 00 00 00 00 00 00 01 00 00 00 00   interval 1 s
    0x43 00 08 00 00 00 00 00 00 00 00 00 00 00 00 00 00   auto power off off
    0x45 01                                                  start recording

The **auto power off has to be turned off as well**: the factory default has
it on (byte 4 of the settings answer is `01`), and with it on the meter
switches itself off after ten minutes without a button press - and with the
meter off the CH340 stops passing data, so the link dies for good.  The
reset is not the only way to turn it off, but it is the way it comes back.

`unit325f_recover.py` does exactly that.

## Still unknown

- The command set behind the `ff01`/`ff03`..`ff0b` write characteristics and
  what their answers mean.
- Whether the auxiliary float at offset 45 is a second sensor, a difference
  value or a reference temperature.
- What command `0x42` (argument `0x24`, answer type `0x04`) does; the app
  sends it in the middle of its flash-read flow.
- The exact capacity of the recording memory. The app allows 80000 records
  (2500 blocks) per request, this meter reported 4439 stored records; the
  "72000 record groups" figure could not be confirmed.

## Tools

| file | purpose |
|---|---|
| `unit325f.py` | stream the live measurements over USB serial |
| `unit325f_ble.py` | stream the live measurements over Bluetooth LE |
| `unit325f_ctl.py` | send commands and decode the answers (info, settings, count, interval, recording, BLE) |
| `unit325f_records.py` | download the stored records (read-only commands) |
| `unit325f_recover.py` | reset the settings and make the meter measure every second again |
| `unit325f_protocol.py` | framing, checksums and record decoding; also decodes a raw capture |

    unit325f_records.py --port /dev/ttyUSB0 -o records.csv
    unit325f_protocol.py capture.bin --csv records.csv
    unit325f_ctl.py settings
    unit325f_recover.py

The `tools/` directory holds the spikes that were used against the
hardware.  They are the evidence behind the sections above:

| file | purpose |
|---|---|
| `tools/check_meter.py` | the whole stack in one go: the stream, the checksums, the rate, the samples and one answer |
| `tools/spike_listen.py` | listen without sending anything - does the link stall on its own? |
| `tools/spike_latency.py` | how long does the answer of a command take? |
| `tools/spike_pulse.py` | send the same command over and over - is every command answered? |
| `tools/spike_order.py` | a command right after the port was opened, and one after the stream has been running |
| `tools/spike_read_settings.py` | read the settings, whatever it takes, and print them byte by byte |
| `tools/spike_settings_map.py` | which byte of the value block belongs to which setting |
| `tools/spike_one.py` | probe one setting and put it back |
| `tools/spike_open.py` | the ways of opening the port (plain, DTR, DTR pulse) |
| `tools/spike_diag.py` | the frames and the answers of one port, in one run |

### Tests

    python3 tests/test_capture.py   # decodes the real capture in tests/
    python3 tests/test_tools.py     # both tools against a simulated meter on a pty

`test_capture.py` checks the capture taken from the meter on 2026-11-28:
every frame checksum, all 32 record checksums, one-second timestamp steps,
and that the request the tool builds is byte-identical to the one the meter
actually received. `test_tools.py` runs both tools against a fake meter on a
pty and checks the live output and the downloaded CSV.

