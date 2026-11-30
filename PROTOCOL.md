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

### The CH340 stops passing data (2026-11-30)

The CH340 in the meter stops passing data after a while.  The meter shows
its readings, the node `/dev/ttyUSB0` is there and the port opens - but
**not a single byte comes through**, in either direction.  Sending a
command does not help either.

Unplugging the USB cable and plugging it in again fixes it every time, and
the meter streams again right away.

This is why the app does not tear the port down and open it again when the
link goes quiet: the port is not broken, the CH340 has stopped, and
reopening it only puts the USB link under more strain.  The app tells the
user to unplug the cable instead.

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
| `0x31` | 6 bytes: year-2000+0x30, month, day, hour, minute, second | | set the device clock |
| `0x32` | start block, block count (uint16 BE each) | type `0x02` | **read stored records** |
| `0x33` | none | type `0x05` | number of stored records (uint32 BE) |
| `0x34` | none | | **erase all stored records** - destructive |
| `0x35` | none | type `0x06` | read the device settings (16 bytes) |
| `0x37` | none | type `0x06` | read the device settings (same as `0x35`) |
| `0x3b` | none | | **reset the settings to factory default, keeps the stored records** |
| `0x42` | 1 byte (`0x24`) | type `0x04` | unknown, part of the app's flash-read flow |
| `0x43` | setting id (uint16 BE), 13-byte value block | | set a device setting |
| `0x44` | bitmask (uint16 BE), 8-byte block | | set a channel value (type / offset) |
| `0x45` | 1 byte: `01` = start recording, `00` = stop | | start/stop the recording |

The vendor app opens the port with `0x30`, `0x31`, `0x35`, `0x37` in that
order.

### Setting ids (command `0x43`)

The 13-byte value block carries the setting; the byte that matters depends on
the id.

| id | value | meaning |
|---|---|---|
| `0x0002` | block[1] | HOLD on/off |
| `0x0004` | block[2] | Bluetooth on/off |
| `0x0020` | block[5..9], uint32 BE | storage / sampling interval in seconds |
| `0x0040` | | measure mode (0 = max, 1 = min, 2 = normal, 3 = avg) |
| `0x0080` | block[10] | temperature unit (0 = °C, 1 = °F, 2 = K) |
| `0x0100` | | difference mode (0 = normal, 1 = T1, 2 = T2, 3 = T3, 4 = T4) |
| `0x0200` | block[12] | mains frequency (0 = 50 Hz, 1 = 60 Hz) |

Setting the interval to one second:

    43 00 20 00 00 00 00 00 00 00 00 01 00 00 00 00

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

### The interval of the value block

The `0x43` example in this document writes the interval as a uint32 at
`block[5..9]`, but the byte example puts the value 1 at `block[8]`.  Both
cannot be true at the same time, and the hardware has to decide.  The
spike `tools/spike_settings_map.py` writes a distinctive value into one
block byte at a time and reports which byte of the `0x35` answer changes -
that byte is the one the written byte belongs to.  Until the spike has run
against the hardware, the interval is written as a uint32 at `block[5:9]`
(the interpretation of the byte example) and **read back after every
write**, so a mismatch is reported instead of silently ignored.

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
settings reset that keeps the stored records:

    0x3b      reset the settings (the stored records are NOT touched)

After the reset the settings come back with HOLD off, difference mode normal,
measure mode normal and the interval intact; the Bluetooth setting has to be
turned back on:

    0x43 00 04 00 00 01 00 00 00 00 00 00 00 00 00 00   bluetooth on
    0x43 00 20 00 00 00 00 00 00 00 00 00 01 00 00 00 00   interval 1 s
    0x45 01                                                  start recording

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

### Tests

    python3 tests/test_capture.py   # decodes the real capture in tests/
    python3 tests/test_tools.py     # both tools against a simulated meter on a pty

`test_capture.py` checks the capture taken from the meter on 2026-11-28:
every frame checksum, all 32 record checksums, one-second timestamp steps,
and that the request the tool builds is byte-identical to the one the meter
actually received. `test_tools.py` runs both tools against a fake meter on a
pty and checks the live output and the downloaded CSV.

