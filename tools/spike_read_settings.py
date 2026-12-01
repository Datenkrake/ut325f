#!/usr/bin/env python3
"""Read the settings of the meter, whatever it takes.

The USB link stalls and dies at unpredictable times, so this script keeps
sending the command until the meter answers.  It prints the answer byte by
byte, so the layout of the settings can be read off it.

Usage:
    python3 tools/spike_read_settings.py [seconds]
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f.link.base import FrameBuffer
from ut325f.link.serial_link import open_serial, resolve_port

NAMES = ["the response type", "unused", "HOLD", "Bluetooth", "auto power off",
         "unused", "interval (low)", "interval", "interval", "interval",
         "measure mode", "unit", "difference mode", "mains frequency",
         "unused", "unused", "unused"]


def main():
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 120.0
    port = resolve_port("/dev/ttyUSB0")
    print("port %s" % port)
    fd = open_serial(port)
    buffer = FrameBuffer()
    deadline = time.time() + seconds
    attempt = 0
    try:
        while time.time() < deadline:
            attempt += 1
            os.write(fd, proto.build_frame(bytes([proto.CMD_READ_SETTING])))
            until = time.time() + 8.0
            while time.time() < until and time.time() < deadline:
                try:
                    chunk = os.read(fd, 4096)
                except BlockingIOError:
                    chunk = b""
                except OSError as exc:
                    print("  the port failed: %s" % exc)
                    return 1
                if not chunk:
                    time.sleep(0.02)
                    continue
                for raw in buffer.feed(chunk):
                    body = proto.frame_body(raw)
                    if body[0] != proto.RESP_SETTING:
                        continue
                    print("\nthe answer came after %d attempt(s):" % attempt)
                    print("  %s" % body.hex(" "))
                    for index, value in enumerate(body):
                        name = NAMES[index] if index < len(NAMES) else "?"
                        print("  %2d  0x%02x  %s" % (index, value, name))
                    return 0
            print("  attempt %d: no answer" % attempt)
    finally:
        os.close(fd)
    print("\nthe meter did not answer in %.0f s" % seconds)
    return 1


if __name__ == "__main__":
    sys.exit(main())
