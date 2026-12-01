#!/usr/bin/env python3
"""Switch the meter's auto power off off - and keep it off.

The meter shuts down after ten minutes without a button press.  With the
meter off, the CH340 stops passing data and the app sees a dead link.  The
auto power off has the setting id 0x0008 (the bit of the third byte of the
value block).

Usage:
    python3 tools/spike_poweroff.py [0|1]
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f.link.base import FrameBuffer
from ut325f.link.serial_link import open_serial, resolve_port


def main():
    value = int(sys.argv[1]) if len(sys.argv) > 1 else 0
    port = resolve_port("/dev/ttyUSB0")
    print("port %s  auto power off -> %d" % (port, value))
    fd = open_serial(port)
    buffer = FrameBuffer()
    try:
        block = bytearray(13)
        block[3] = value
        os.write(fd, proto.build_frame(
            proto.cmd_set_setting_payload(proto.SETTING_AUTO_POWER_OFF,
                                          bytes(block))))
        time.sleep(0.5)
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                chunk = os.read(fd, 4096)
            except BlockingIOError:
                chunk = b""
            if not chunk:
                time.sleep(0.02)
                continue
            for raw in buffer.feed(chunk):
                body = proto.frame_body(raw)
                if body[0] != proto.RESP_SETTING:
                    continue
                print("  the settings: %s" % body.hex(" "))
                print("  byte 4 (the auto power off): %s"
                      % ("on" if body[4] else "off"))
                return 0 if not body[4] else 1
        print("  the meter did not answer")
    finally:
        os.close(fd)
    return 1


if __name__ == "__main__":
    sys.exit(main())
