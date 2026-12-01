#!/usr/bin/env python3
"""Try the shapes of the download command.

The meter answers the record count but not the download.  This script tries
the plausible shapes of the 0x32 command in a round robin, so the meter can
be awake for one of them.

Usage:
    python3 tools/spike_download_shapes.py [seconds]
"""
import os
import sys
import time
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f.link.base import FrameBuffer
from ut325f.link.serial_link import open_serial, resolve_port

SHAPES = [
    ("start 0, 1 block", bytes.fromhex("32 00 00 00 01")),
    ("start 0, 2 blocks", bytes.fromhex("32 00 00 00 02")),
    ("start 0, 60 records", bytes.fromhex("32 00 00 00 3c")),
    ("start 0, 32 records", bytes.fromhex("32 00 00 00 20")),
    ("start 0, 0", bytes.fromhex("32 00 00 00 00")),
    ("start 0, 1 block, flag", bytes.fromhex("32 00 00 00 01 01")),
    ("start 0, 2 blocks, flag", bytes.fromhex("32 00 00 00 02 01")),
]


def main():
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 180.0
    port = resolve_port("/dev/ttyUSB0")
    print("port %s" % port)
    fd = open_serial(port)
    buffer = FrameBuffer()
    deadline = time.time() + seconds
    index = 0
    hits = Counter()
    try:
        while time.time() < deadline:
            label, payload = SHAPES[index % len(SHAPES)]
            index += 1
            os.write(fd, proto.build_frame(payload))
            until = min(deadline, time.time() + 6.0)
            seen = Counter()
            while time.time() < until:
                try:
                    chunk = os.read(fd, 4096)
                except BlockingIOError:
                    chunk = b""
                if not chunk:
                    time.sleep(0.02)
                    continue
                for raw in buffer.feed(chunk):
                    body = proto.frame_body(raw)
                    seen[body[0]] += 1
                    if body[0] not in (proto.RESP_MEASUREMENT,):
                        print("   %s -> type 0x%02x len %d %s"
                              % (label, body[0], len(raw), raw[:14].hex(" ")))
                        hits[label] += 1
            print("  %s  %s" % (label, dict(seen)))
    finally:
        os.close(fd)
    print("the shapes that got an answer: %s" % dict(hits))
    return 0


if __name__ == "__main__":
    sys.exit(main())
