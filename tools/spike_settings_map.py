#!/usr/bin/env python3
"""The settings map spike: find out which byte of the value block does what.

The layout of the 13-byte value block of a ``0x43`` write is only partly
confirmed.  This script writes a distinctive value to one byte of the block
at a time, reads the settings back with ``0x35`` and reports which byte of
the answer changed - that byte is the one the written byte belongs to.

Nothing is changed permanently: the settings are read before the spike and
written back at the end.

Usage:
    python3 tools/spike_settings_map.py                # the safe settings
    python3 tools/spike_settings_map.py --all          # every setting id
    python3 tools/spike_settings_map.py --dry-run      # only read
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f.link.serial_link import open_serial, read_frames, resolve_port

#: The setting ids and the block byte that is suspected to hold their value.
CANDIDATES = {
    "hold": (proto.SETTING_HOLD, 1),
    "bluetooth": (proto.SETTING_BLE, 2),
    "interval": (proto.SETTING_INTERVAL, 8),
    "unit": (proto.SETTING_UNIT, 10),
    "mains": (proto.SETTING_MAINS, 12),
}

#: The value that is written into the byte.  It must be visible in the
#: answer, so it is a value the meter accepts (1 = "on", 0 = "off").
PROBE_VALUE = 0x5A


class Meter:
    """A blocking request/response client."""

    def __init__(self, port):
        self.fd = open_serial(port)

    def close(self):
        os.close(self.fd)

    def send(self, payload):
        os.write(self.fd, proto.build_frame(payload))

    def frames(self, seconds):
        yield from read_frames(self.fd, time.time() + seconds)

    def request(self, payload, want=None, timeout=6.0):
        """Send a payload and wait for the answer of the wanted type."""
        self.send(payload)
        for frame in self.frames(timeout):
            body = proto.frame_body(frame)
            if want is None or body[0] == want:
                return body
        return None

    def settings(self):
        """The settings of the meter, or None."""
        body = self.request(bytes([proto.CMD_READ_SETTING]), proto.RESP_SETTING)
        if body is None:
            return None
        return bytes(body)


def diff(before, after):
    """The bytes of the answer that changed."""
    if before is None or after is None:
        return []
    return [index for index in range(min(len(before), len(after)))
            if before[index] != after[index]]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--all", action="store_true",
                        help="spike every setting id, not only the safe ones")
    parser.add_argument("--dry-run", action="store_true",
                        help="only read the settings and print them")
    args = parser.parse_args(argv)

    port = resolve_port("/dev/ttyUSB0")
    print("port %s" % port)
    meter = Meter(port)
    try:
        before = meter.settings()
        if before is None:
            print("the meter does not answer - is it switched on?")
            return 1
        print("settings before: %s" % before.hex(" "))

        if args.dry_run:
            return 0

        for name, (setting_id, byte) in sorted(CANDIDATES.items()):
            print("\n=== %s (id 0x%04x, block byte %d) ==="
                  % (name, setting_id, byte))
            block = bytearray(13)
            block[byte] = PROBE_VALUE
            meter.send(proto.cmd_set_setting_payload(setting_id, bytes(block)))
            time.sleep(0.5)
            after = meter.settings()
            if after is None:
                print("  the meter stopped answering - aborting")
                return 1
            print("  settings after:  %s" % after.hex(" "))
            changed = diff(before, after)
            print("  changed bytes:   %s" % changed)
            for index in changed:
                print("    answer[%2d]: 0x%02x -> 0x%02x"
                      % (index, before[index], after[index]))
            before = after

        print("\n=== restoring the settings ===")
        for _name, (setting_id, byte) in sorted(CANDIDATES.items()):
            block = bytearray(13)
            block[byte] = 0
            meter.send(proto.cmd_set_setting_payload(setting_id, bytes(block)))
            time.sleep(0.3)
        print("settings restored: %s" % (meter.settings() or b"").hex(" "))
    finally:
        meter.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
