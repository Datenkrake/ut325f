#!/usr/bin/env python3
"""Talk to the meter at the byte level and show everything that comes back.

Usage:
    python3 tools/spike_raw.py            # just listen for 10 s
    python3 tools/spike_raw.py 30         # send 0x30 and show the answer
"""
import os
import select
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f.link.serial_link import open_serial, resolve_port


def main(argv):
    send = argv[0] if argv else ""
    seconds = float(argv[1]) if len(argv) > 1 else 10.0

    port = resolve_port("/dev/ttyUSB0")
    print("port %s" % port)
    fd = open_serial(port)

    if send:
        payload = bytes.fromhex(send.replace(" ", ""))
        frame = proto.build_frame(payload)
        print("-> %s" % frame.hex(" "))
        os.write(fd, frame)

    deadline = time.time() + seconds
    total = 0
    while time.time() < deadline:
        ready, _, _ = select.select([fd], [], [], 0.5)
        if not ready:
            continue
        chunk = os.read(fd, 4096)
        if not chunk:
            continue
        total += len(chunk)
        print("<- %s" % chunk.hex(" "))
    print("%d bytes in %.0f s" % (total, seconds))
    os.close(fd)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
