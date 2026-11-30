#!/usr/bin/env python3
"""Send several commands over one port and show what each one answers.

The meter sometimes answers the first command and then goes quiet.  This
script keeps the port open and sends the commands one after the other, so
the behaviour can be told apart from "the meter only answers the first
command on a fresh port".

Usage:
    python3 tools/spike_one_port.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f.link.serial_link import open_serial, read_frames, resolve_port

WAIT = 12.0


def main():
    port = resolve_port("/dev/ttyUSB0")
    print("port %s" % port)
    fd = open_serial(port)

    now = time.localtime()
    commands = [
        ("0x30 device info", bytes([proto.CMD_DEVICE_INFO])),
        ("0x30 device info again", bytes([proto.CMD_DEVICE_INFO])),
        ("0x35 read settings", bytes([proto.CMD_READ_SETTING])),
        ("0x33 record count", bytes([proto.CMD_GET_RECORD_COUNT])),
        ("0x37 read info", bytes([proto.CMD_READ_INFO])),
        ("0x31 set clock", proto.cmd_set_rtc_payload(
            now.tm_year, now.tm_mon, now.tm_mday,
            now.tm_hour, now.tm_min, now.tm_sec)),
        ("0x30 device info at the end", bytes([proto.CMD_DEVICE_INFO])),
    ]

    for label, payload in commands:
        frame = proto.build_frame(payload)
        print("\n--- %s : %s" % (label, frame.hex(" ")))
        os.write(fd, frame)
        deadline = time.time() + WAIT
        got = 0
        for raw in read_frames(fd, deadline):
            body = proto.frame_body(raw)
            if body[0] == proto.RESP_MEASUREMENT:
                continue
            print("    <- type 0x%02x  %s" % (body[0], body[1:].hex(" ")[:80]))
            got += 1
        if not got:
            print("    (nothing)")

    os.close(fd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
