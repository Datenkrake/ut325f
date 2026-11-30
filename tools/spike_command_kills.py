#!/usr/bin/env python3
"""Does the meter stop streaming when it is sent a command?

The app opens the port and sends 0x30, 0x35 and 0x33 to read the state.
The meter answered those commands at the beginning of the session - and
then it went silent.  This script measures the bytes that arrive before and
after a command, so it is clear whether the command is what silences it.

Usage:
    python3 tools/spike_command_kills.py
"""
import os
import select
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f.link.serial_link import open_serial, resolve_port

COMMANDS = [
    ("0x30 device info", bytes([proto.CMD_DEVICE_INFO])),
    ("0x35 read settings", bytes([proto.CMD_READ_SETTING])),
    ("0x33 record count", bytes([proto.CMD_GET_RECORD_COUNT])),
    ("0x31 set clock", proto.cmd_set_rtc_payload(2026, 11, 30, 20, 30, 0)),
    ("0x37 read info", bytes([proto.CMD_READ_INFO])),
]


def listen(fd, seconds):
    """The bytes that arrive within the time."""
    end = time.time() + seconds
    total = 0
    while time.time() < end:
        ready, _, _ = select.select([fd], [], [], 0.2)
        if not ready:
            continue
        chunk = os.read(fd, 4096)
        if chunk:
            total += len(chunk)
    return total


def main():
    fd = open_serial(resolve_port("/dev/ttyUSB0"))
    try:
        print("the meter streams on its own.  This script sends one command")
        print("after the other and watches what happens.\n")
        before = listen(fd, 6.0)
        print("before any command: %d bytes" % before)
        if not before:
            print("  the meter is already silent - unplug it and try again")
            return 1

        for label, payload in COMMANDS:
            os.write(fd, proto.build_frame(payload))
            after = listen(fd, 6.0)
            print("after %-22s %d bytes" % (label, after))
            if not after:
                print("  -> the meter went silent")
                break
    finally:
        os.close(fd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
