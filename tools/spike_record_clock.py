#!/usr/bin/env python3
"""Settle the year encoding of the meter on the hardware.

The *Stored records* carry the year byte of the meter's clock, and the app
sets that clock with the command 0x31.  The two have to use the same
convention, otherwise the year of every record is wrong:

- the byte is the year - 2000 (26 for 2026), or
- the byte is (year - 2000) + 0x30 (74 for 2026).

The script sets the clock with one of the two encodings, records a few
seconds, downloads the records and prints the **raw** year byte of the ones
that the run itself produced.  Only those say something about this run - the
records of the earlier runs carry the byte of the clock of that time.

The meter sleeps: it only wakes up every few dozen seconds, so every command
is sent again and again, and only while the link is delivering frames.

Usage:
    python3 tools/spike_record_clock.py             # the encoding of the app
    python3 tools/spike_record_clock.py plain       # year - 2000
    python3 tools/spike_record_clock.py plus30      # year - 2000 + 0x30
"""
import asyncio
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f import records as records_module
from ut325f.device import Device
from ut325f.link.serial_link import SerialLink, resolve_port

#: The two encodings of the year byte, by name.
ENCODINGS = {
    "plain": lambda year: year - 2000,
    "plus30": lambda year: (year - 2000) + 0x30,
}
#: How long the meter is given to wake up.
WAKE_TIMEOUT = 120.0
#: How often a command is sent again - the meter only answers when it wakes.
RETRIES = 8
#: How long the recording runs.
RECORD_SECONDS = 30.0


def set_clock_payload(encoding, when=None):
    """The payload of the command 0x31 with the given year encoding."""
    when = time.localtime() if when is None else when
    year_byte = ENCODINGS[encoding](when.tm_year)
    payload = bytes([proto.CMD_SET_RTC, year_byte, when.tm_mon, when.tm_mday,
                     when.tm_hour, when.tm_min, when.tm_sec])
    return payload, year_byte


async def send_awake(device, payload, label):
    """Send a command while the link is awake.

    The meter sleeps and only wakes up every few dozen seconds.  A command
    that is written while the link is asleep is lost, so it is written again
    and again - and every time only when a frame has just arrived.
    """
    for attempt in range(RETRIES):
        await device.wait_for_frames(timeout=15.0, fresh=1.0)
        await device.send(payload)
        print("    %s: sent (%d/%d)" % (label, attempt + 1, RETRIES))
        await asyncio.sleep(1.0)


async def record_count(device):
    """The number of the records the meter holds."""
    for attempt in range(RETRIES):
        try:
            return await device.record_count(timeout=30.0)
        except Exception:
            print("    record count: no answer (%d/%d)" % (attempt + 1, RETRIES))
    return None


async def download(device):
    """The records of the meter, newest last."""
    download = records_module.RecordDownload(device)
    await download.run()
    return download.records


async def main(encoding):
    port = resolve_port("/dev/ttyUSB0")
    print("port %s, the year is sent as %r" % (port, encoding))

    link = SerialLink(port)
    device = Device(link, timeout=30.0)
    await device.start()
    try:
        print("  waiting for the meter to wake up ...")
        awake = await device.wait_for_frames(timeout=WAKE_TIMEOUT, fresh=5.0)
        print("  the link is %s" % ("awake" if awake else "still quiet"))

        before = await record_count(device)
        print("  the meter holds %s record(s)" % before)

        now = time.localtime()
        payload, year_byte = set_clock_payload(encoding, now)
        print("  set the clock: %04d-%02d-%02d %02d:%02d:%02d "
              "(the year byte is 0x%02x = %d)"
              % (now.tm_year, now.tm_mon, now.tm_mday,
                 now.tm_hour, now.tm_min, now.tm_sec, year_byte, year_byte))
        await send_awake(device, payload, "set the clock")

        # The recording is started and stopped again - and the start is sent
        # once more while the meter is awake, so the recording really runs.
        await send_awake(device, proto.cmd_recording_payload(True),
                         "start the recording")
        print("  recording for %.0f s" % RECORD_SECONDS)
        await asyncio.sleep(RECORD_SECONDS)
        after = await record_count(device)
        print("  the meter holds %s record(s) now" % after)
        await send_awake(device, proto.cmd_recording_payload(False),
                         "stop the recording")

        print("  downloading the records ...")
        records = await download(device)
    finally:
        await device.stop()

    if not records:
        print("no records - the meter did not answer the download")
        return 1

    # Only the records of this run say something about the encoding: the
    # ones of the earlier runs carry the byte of the clock of that time.
    fresh = [record for record in records
             if before is None or record["index"] >= before]
    if not fresh:
        print("\nthe meter did not record anything - the year byte of the "
              "old records says nothing about this run")
        return 1

    host_year = time.localtime().tm_year
    print("\nhost year: %d, %d new record(s)" % (host_year, len(fresh)))
    for record in fresh[-5:]:
        byte = int(record["raw"][20:22], 16)
        print("  %04d-%02d-%02d %02d:%02d:%02d  the raw year byte is 0x%02x = %d"
              % (record["year"], record["month"], record["day"],
                 record["hour"], record["minute"], record["second"],
                 byte, byte))
    byte = int(fresh[-1]["raw"][20:22], 16)
    print("\nthe meter stored the year byte %d." % byte)
    if byte == host_year - 2000:
        print("The meter stores the byte as it is: the year - 2000 goes in "
              "and the year - 2000 comes out.\nThe encoder is wrong - it has "
              "to send the year - 2000.")
    elif byte == (host_year - 2000) + 0x30:
        print("The meter converts the byte: the year - 2000 + 0x30 goes in "
              "and the year - 2000 comes out.\nThe encoder is right, the "
              "decoder is wrong - it has to subtract 0x30.")
    else:
        print("The meter stored a year byte of %d - neither convention fits."
              % byte)
    return 0


if __name__ == "__main__":
    encoding = sys.argv[1] if len(sys.argv) > 1 else "plus30"
    if encoding not in ENCODINGS:
        print(__doc__)
        sys.exit(2)
    sys.exit(asyncio.run(main(encoding)))
