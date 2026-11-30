#!/usr/bin/env python3
"""Watch the raw bytes of the port, with and without commands.

The meter may be answering with something that is not a valid frame - the
frame buffer would drop it.  This script shows every byte that arrives, so
a wrong baud rate or a different protocol becomes visible.

Usage:
    python3 tools/spike_watch.py [seconds]
"""
import os
import select
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f.link.serial_link import open_serial, resolve_port


def watch(fd, seconds, label):
    """Every byte that arrives within the time."""
    deadline = time.time() + seconds
    total = 0
    print("--- %s ---" % label)
    while time.time() < deadline:
        ready, _, _ = select.select([fd], [], [], 0.3)
        if not ready:
            continue
        chunk = os.read(fd, 4096)
        if not chunk:
            continue
        total += len(chunk)
        print("  %s" % chunk.hex(" "))
    print("  %d bytes" % total)
    return total


def main():
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 15.0
    port = resolve_port("/dev/ttyUSB0")
    print("port %s" % port)
    fd = open_serial(port)

    watch(fd, 5.0, "just listening")

    print("\nsending 0x30 and watching")
    os.write(fd, proto.build_frame(bytes([proto.CMD_DEVICE_INFO])))
    watch(fd, seconds, "after 0x30")

    print("\nsending the vendor sequence back to back")
    now = time.localtime()
    for payload in (bytes([proto.CMD_DEVICE_INFO]),
                    proto.cmd_set_rtc_payload(now.tm_year, now.tm_mon, now.tm_mday,
                                             now.tm_hour, now.tm_min, now.tm_sec),
                    bytes([proto.CMD_READ_SETTING]),
                    bytes([proto.CMD_READ_INFO])):
        os.write(fd, proto.build_frame(payload))
    watch(fd, seconds, "after the vendor sequence")

    os.close(fd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
