#!/usr/bin/env python3
"""Does the meter answer every command, or only the first one?

The app read the device info right after the link came up and then the
settings did not answer.  This script opens the port, sends the same
command again and again, and shows which one is answered - so it is clear
whether the meter goes quiet after a while or only ever answers once.

Usage:
    python3 tools/spike_repeat.py [command] [count]
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f.link.serial_link import open_serial, read_frames, resolve_port


def main():
    command = int(sys.argv[1], 16) if len(sys.argv) > 1 else proto.CMD_DEVICE_INFO
    count = int(sys.argv[2]) if len(sys.argv) > 2 else 5

    port = resolve_port("/dev/ttyUSB0")
    print("port %s" % port)
    fd = open_serial(port)

    for index in range(count):
        os.write(fd, proto.build_frame(bytes([command])))
        answered = []
        for raw in read_frames(fd, time.time() + 4.0):
            body = proto.frame_body(raw)
            answered.append("0x%02x" % body[0])
        print("  %d x 0x%02x -> %s" % (index + 1, command,
                                        ", ".join(answered) or "NOTHING"))

    os.close(fd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
