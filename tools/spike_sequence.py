#!/usr/bin/env python3
"""Try the vendor's command order against the meter and show what comes back.

The vendor app opens the port with 0x30, 0x31 (set clock), 0x35 and 0x37.
Maybe the meter only answers after that sequence.

Usage:
    python3 tools/spike_sequence.py
"""
import os
import select
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f.link.serial_link import open_serial, resolve_port


def main():
    port = resolve_port("/dev/ttyUSB0")
    print("port %s" % port)
    fd = open_serial(port)
    now = time.localtime()

    steps = [
        ("0x30 device info", bytes([proto.CMD_DEVICE_INFO])),
        ("0x31 set clock", proto.cmd_set_rtc_payload(
            now.tm_year, now.tm_mon, now.tm_mday,
            now.tm_hour, now.tm_min, now.tm_sec)),
        ("0x35 read settings", bytes([proto.CMD_READ_SETTING])),
        ("0x37 read info", bytes([proto.CMD_READ_INFO])),
        ("0x30 device info again", bytes([proto.CMD_DEVICE_INFO])),
        ("0x33 record count", bytes([proto.CMD_GET_RECORD_COUNT])),
    ]

    for label, payload in steps:
        frame = proto.build_frame(payload)
        print("\n--- %s : %s" % (label, frame.hex(" ")))
        os.write(fd, frame)
        deadline = time.time() + 3.0
        while time.time() < deadline:
            ready, _, _ = select.select([fd], [], [], 0.2)
            if not ready:
                continue
            chunk = os.read(fd, 4096)
            if not chunk:
                continue
            print("    <- %s" % chunk.hex(" "))

    os.close(fd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
