#!/usr/bin/env python3
"""Send the vendor's connect sequence back to back and listen.

The vendor app opens the port with 0x30, 0x31 (set clock), 0x35 and 0x37
and does not wait for the answers in between.  This script does the same and
then listens for a while, so it is visible whether the meter answers the
sequence or the commands that follow it.

Usage:
    python3 tools/spike_connect.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f.link.serial_link import open_serial, read_frames, resolve_port


def main():
    port = resolve_port("/dev/ttyUSB0")
    print("port %s" % port)
    fd = open_serial(port)
    now = time.localtime()

    sequence = [
        bytes([proto.CMD_DEVICE_INFO]),
        proto.cmd_set_rtc_payload(now.tm_year, now.tm_mon, now.tm_mday,
                                  now.tm_hour, now.tm_min, now.tm_sec),
        bytes([proto.CMD_READ_SETTING]),
        bytes([proto.CMD_READ_INFO]),
    ]

    print("=== the sequence, back to back ===")
    for payload in sequence:
        frame = proto.build_frame(payload)
        print("-> %s" % frame.hex(" "))
        os.write(fd, frame)
    time.sleep(2.0)

    print("\n=== listening for 20 s ===")
    got = 0
    for raw in read_frames(fd, time.time() + 20.0):
        body = proto.frame_body(raw)
        if body[0] == proto.RESP_MEASUREMENT:
            continue
        print("<- type 0x%02x  %s" % (body[0], body[1:].hex(" ")[:80]))
        got += 1
    print("%d answer(s)" % got)

    print("\n=== one more command ===")
    os.write(fd, proto.build_frame(bytes([proto.CMD_GET_RECORD_COUNT])))
    got = 0
    for raw in read_frames(fd, time.time() + 10.0):
        body = proto.frame_body(raw)
        if body[0] == proto.RESP_MEASUREMENT:
            continue
        print("<- type 0x%02x  %s" % (body[0], body[1:].hex(" ")[:80]))
        got += 1
    print("%d answer(s)" % got)

    os.close(fd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
