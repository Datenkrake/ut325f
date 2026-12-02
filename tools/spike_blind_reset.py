#!/usr/bin/env python3
"""Send the reset blind and see whether the meter comes back.

The reset (0x3b) and the other writes do not need an answer from the
meter, so they can be sent to a meter that does not answer at all.  This
script sends the whole sequence without waiting for anything and then
checks whether the meter answers afterwards.

Usage:
    python3 tools/spike_blind_reset.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f import settings as settings_module
from ut325f.link.serial_link import open_serial, read_frames, resolve_port


def main():
    port = resolve_port("/dev/ttyUSB0")
    if not port or not os.path.exists(port):
        print("the meter is not on USB")
        return 1
    print("port %s" % port)
    fd = open_serial(port)
    now = time.localtime()

    sequence = [
        ("set the clock", proto.cmd_set_rtc_payload(
            now.tm_year, now.tm_mon, now.tm_mday,
            now.tm_hour, now.tm_min, now.tm_sec)),
        ("reset the settings", bytes([proto.CMD_RESET_SETTINGS])),
        ("the interval = 1 s", settings_module.write_payload("interval", 1)),
        ("the meter's Bluetooth on", proto.cmd_set_setting_payload(
            proto.SETTING_BLE, bytes([0, 0, 1] + [0] * 10))),
        ("start the recording", proto.cmd_recording_payload(True)),
    ]

    print("\n=== sending the sequence, not waiting for answers ===")
    for label, payload in sequence:
        os.write(fd, proto.build_frame(payload))
        print("  -> %s" % label)
        time.sleep(0.3)

    print("\n=== waiting 5 s ===")
    time.sleep(5)

    print("\n=== does the meter answer now? ===")
    os.write(fd, proto.build_frame(bytes([proto.CMD_DEVICE_INFO])))
    got = 0
    for raw in read_frames(fd, time.time() + 10.0):
        body = proto.frame_body(raw)
        if body[0] == proto.RESP_MEASUREMENT:
            print("  <- a measurement frame")
            got += 1
            continue
        print("  <- type 0x%02x  %s" % (body[0], body[1:].hex(" ")[:60]))
        got += 1
    if not got:
        print("  nothing")
    else:
        print("\n  the meter answered %d time(s)" % got)

    os.close(fd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
