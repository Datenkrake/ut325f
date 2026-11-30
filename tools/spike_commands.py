#!/usr/bin/env python3
"""Try every command of the protocol, one process per command.

The meter sometimes needs a while to answer, and it sometimes only answers
after the vendor's connect sequence.  This script opens the port fresh for
every command, sends the command and waits a long time for the answer.

Usage:
    python3 tools/spike_commands.py            # every command
    python3 tools/spike_commands.py 35 33      # only these commands
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f.link.serial_link import open_serial, read_frames, resolve_port

WAIT = 25.0


def describe(body):
    """A short description of an answer."""
    rtype = body[0]
    if rtype == proto.RESP_DEVICE_INFO and len(body) == 0x17:
        name, major, minor = proto.decode_device_info(body)
        return "device %r firmware %d.%d" % (name, major, minor)
    if rtype == proto.RESP_RECORD_COUNT and len(body) == 5:
        return "stored records: %d" % proto.decode_record_count(body)
    if rtype == proto.RESP_SETTING:
        return "settings: " + body[1:].hex(" ")
    if rtype == proto.RESP_MEASUREMENT:
        return "a measurement frame"
    if rtype == proto.RESP_RECORD_BLOCK:
        return "a record block"
    return "payload: " + body[1:].hex(" ")


def try_command(label, payload, wait=WAIT):
    """Open the port, send one command and show the answers."""
    fd = open_serial(resolve_port("/dev/ttyUSB0"))
    try:
        frame = proto.build_frame(payload)
        os.write(fd, frame)
        answers = []
        deadline = time.time() + wait
        for raw in read_frames(fd, deadline):
            body = proto.frame_body(raw)
            if body[0] == proto.RESP_MEASUREMENT:
                continue
            answers.append(body)
        if not answers:
            print("%-24s -> nothing in %.0f s" % (label, wait))
            return False
        for body in answers:
            print("%-24s -> type 0x%02x  %s" % (label, body[0], describe(body)))
        return True
    finally:
        os.close(fd)


def main(argv):
    now = time.localtime()
    commands = [
        ("0x30 device info", bytes([proto.CMD_DEVICE_INFO])),
        ("0x33 record count", bytes([proto.CMD_GET_RECORD_COUNT])),
        ("0x35 read settings", bytes([proto.CMD_READ_SETTING])),
        ("0x37 read info", bytes([proto.CMD_READ_INFO])),
        ("0x31 set clock", proto.cmd_set_rtc_payload(
            now.tm_year, now.tm_mon, now.tm_mday,
            now.tm_hour, now.tm_min, now.tm_sec)),
    ]
    if argv:
        wanted = set(argv)
        commands = [item for item in commands
                    if item[0].split()[0] in wanted]

    # The connect sequence of the vendor app first.
    print("=== the vendor connect sequence ===")
    for label, payload in commands[:4]:
        try_command(label, payload, wait=6.0)

    print("\n=== every command on a fresh port ===")
    for label, payload in commands:
        try_command(label, payload)
        time.sleep(1.0)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
