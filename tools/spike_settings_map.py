#!/usr/bin/env python3
"""The settings map spike: find out which byte of the value block does what.

The layout of the 13-byte value block of a ``0x43`` write is only partly
confirmed.  This script writes a value to one byte of the block at a time,
reads the settings back with ``0x35`` and reports which byte of the answer
changed - that byte is the one the written byte belongs to.

Only **valid** values are written: ``0``/``1`` for HOLD, Bluetooth, the unit
and the mains frequency, and ``2`` for the sampling interval (two seconds is
a valid interval).  Every field that changed is written back at the end, so
the spike leaves the meter the way it found it.

The interval is only probed at the byte that is valid under both readings of
the layout (a uint32 at ``block[5:9]`` or a single byte at ``block[8]``) -
every other byte of the interval would make the meter sample once every few
hours.  After every write the interval is checked, and the spike stops when
it left the sane range.

The USB link stalls now and then, and a command that is sent during a stall
is lost, so every command is sent again until it is answered.

Usage:
    python3 tools/spike_settings_map.py                # the safe settings
    python3 tools/spike_settings_map.py --dry-run      # only read
    python3 tools/spike_settings_map.py --settle 20    # wait for the stream
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f import settings as settings_module
from ut325f.link.serial_link import open_serial, read_frames, resolve_port

#: The setting ids the spike probes.
CANDIDATES = {
    "hold": proto.SETTING_HOLD,
    "bluetooth": proto.SETTING_BLE,
    "unit": proto.SETTING_UNIT,
    "mains": proto.SETTING_MAINS,
}

#: The block byte that is suspected to hold the value of every setting.
#: The answer byte of a field is its block byte plus one.
SUSPECTED = {
    "hold": 1,
    "bluetooth": 2,
    "unit": 10,
    "mains": 12,
}

#: The interval is only probed at the byte that is valid under both readings
#: of the layout: a uint32 at block[5:9] and a single byte at block[8] give
#: the same interval for every value below 256.
INTERVAL_BYTES = (8,)

#: The value that is written into the byte.  It has to be a value the meter
#: accepts, and it has to be visible in the answer.
PROBE_VALUES = {
    "hold": 1,
    "bluetooth": 1,
    "unit": 1,
    "mains": 1,
    "interval": 2,
}

#: The interval has to stay in this range - a bigger one stops the meter.
SAFE_INTERVAL = (1, 3600)

#: The offset of the interval in the answer of 0x35.
INTERVAL_OFFSET = 9


class Meter:
    """A blocking request/response client."""

    def __init__(self, port, timeout=6.0, tries=4):
        self.fd = open_serial(port)
        self.timeout = timeout
        self.tries = tries

    def close(self):
        os.close(self.fd)

    def send(self, payload):
        os.write(self.fd, proto.build_frame(payload))

    def frames(self, seconds):
        yield from read_frames(self.fd, time.time() + seconds)

    def request(self, payload, want=None):
        """Send a payload and wait for the answer of the wanted type.

        The link stalls now and then and a command that is sent during a
        stall is lost, so the command is sent again until it is answered.
        """
        for attempt in range(self.tries):
            self.send(payload)
            for frame in self.frames(self.timeout):
                body = proto.frame_body(frame)
                if want is None or body[0] == want:
                    return body
            print("    (no answer, attempt %d of %d)"
                  % (attempt + 1, self.tries))
        return None

    def settings(self):
        """The settings of the meter, or None."""
        body = self.request(bytes([proto.CMD_READ_SETTING]), proto.RESP_SETTING)
        if body is None:
            return None
        return bytes(body)

    def settle(self, seconds):
        """Read the frames for a while, so the meter is talking.

        A command that arrives before the meter has pushed anything is the
        one it is most likely to ignore.
        """
        frames = 0
        for _frame in self.frames(seconds):
            frames += 1
        return frames


def diff(before, after):
    """The bytes of the answer that changed."""
    if before is None or after is None:
        return []
    return [index for index in range(min(len(before), len(after)))
            if before[index] != after[index]]


def interval_of(settings):
    """The interval in the answer of the meter."""
    if settings is None or len(settings) <= INTERVAL_OFFSET:
        return None
    return settings[INTERVAL_OFFSET]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true",
                        help="only read the settings and print them")
    parser.add_argument("--settle", type=float, default=15.0,
                        help="seconds to listen before the first command")
    parser.add_argument("--timeout", type=float, default=15.0,
                        help="seconds a command waits for its answer")
    parser.add_argument("--sweep", action="store_true",
                        help="probe every byte of the block, not only the "
                             "suspected one (it takes a long time)")
    args = parser.parse_args(argv)

    port = resolve_port("/dev/ttyUSB0")
    print("port %s" % port)
    meter = Meter(port, timeout=args.timeout, tries=3)
    # The block byte of every setting id, as the spike finds it out.
    offsets = {}
    try:
        if args.settle > 0:
            print("listening for %.0f s ..." % args.settle)
            print("  %d frame(s) arrived" % meter.settle(args.settle))

        before = meter.settings()
        if before is None:
            print("the meter does not answer - is it switched on?")
            print("If the port opens and not a single byte comes through, the")
            print("CH340 has stopped: unplug the cable and plug it in again.")
            return 1
        print("settings before: %s" % before.hex(" "))
        original = before
        original_interval = interval_of(before)

        if args.dry_run:
            return 0

        plan = [("interval", proto.SETTING_INTERVAL, INTERVAL_BYTES)]
        if args.sweep:
            # Every byte of the block, one after the other.
            plan += [(name, setting_id, range(13))
                     for name, setting_id in sorted(CANDIDATES.items())]
        else:
            # Only the byte that is suspected to hold the value - the link
            # only lives for a minute or two, and a sweep of every byte
            # would take much longer than that.
            plan += [(name, setting_id, (SUSPECTED[name],))
                     for name, setting_id in sorted(CANDIDATES.items())]

        for name, setting_id, block_bytes in plan:
            print("\n=== %s (id 0x%04x) ===" % (name, setting_id))
            for block_byte in block_bytes:
                value = PROBE_VALUES[name]
                block = bytearray(13)
                block[block_byte] = value
                meter.send(proto.cmd_set_setting_payload(setting_id, bytes(block)))
                time.sleep(0.5)
                after = meter.settings()
                if after is None:
                    print("  the meter stopped answering - aborting")
                    _restore(meter, offsets, original)
                    return 1
                interval = interval_of(after)
                if interval is not None and not SAFE_INTERVAL[0] <= interval <= SAFE_INTERVAL[1]:
                    print("  the interval is now %s s - that is not safe!" % interval)
                    _restore_interval(meter, original_interval)
                    return 1
                changed = diff(before, after)
                print("  block[%2d] = %d -> changed answer bytes %s"
                      % (block_byte, value, changed))
                for index in changed:
                    print("    answer[%2d]: 0x%02x -> 0x%02x"
                          % (index, before[index], after[index]))
                    # The answer byte of a field is its block byte plus one.
                    offsets[name] = index - 1
                before = after

        print("\n=== restoring the settings ===")
        _restore(meter, offsets, original)
        print("settings restored: %s" % (meter.settings() or b"").hex(" "))
        print("the block byte of every setting: %s" % offsets)
    finally:
        meter.close()
    return 0


def _restore(meter, offsets, settings):
    """Write the settings that the spike changed back."""
    for name, block_byte in sorted(offsets.items()):
        answer_byte = block_byte + 1
        if answer_byte >= len(settings):
            continue
        value = settings[answer_byte]
        block = bytearray(13)
        block[block_byte] = value
        meter.send(proto.cmd_set_setting_payload(
            dict(CANDIDATES)[name] if name in CANDIDATES else proto.SETTING_INTERVAL,
            bytes(block)))
        time.sleep(0.4)
        print("  %s: block[%d] = %d" % (name, block_byte, value))
    _restore_interval(meter, interval_of(settings))


def _restore_interval(meter, interval):
    """Write the interval back - the one write that is always safe."""
    if interval is None:
        return
    meter.send(settings_module.write_payload("interval", interval))
    time.sleep(0.5)


if __name__ == "__main__":
    sys.exit(main())
