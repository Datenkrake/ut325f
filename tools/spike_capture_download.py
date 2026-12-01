#!/usr/bin/env python3
"""Capture the raw answer of the download command and save it.

The meter answers 0x32 - but the answer arrives in bursts and the CH340
loses bytes in them, so the size of the answer differs from run to run.
This script saves the raw stream of a request into a file, so it can be
analysed afterwards.

Usage:
    python3 tools/spike_capture_download.py [blocks] [seconds] [out.bin]
"""
import os
import select
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f.link.serial_link import open_serial, resolve_port


def read_available(fd):
    """Everything the port has to offer."""
    out = bytearray()
    while True:
        try:
            chunk = os.read(fd, 65536)
        except BlockingIOError:
            break
        if not chunk:
            break
        out.extend(chunk)
    return bytes(out)


def main(argv):
    blocks = int(argv[0]) if argv else 1
    seconds = float(argv[1]) if len(argv) > 1 else 30.0
    out = argv[2] if len(argv) > 2 else "/tmp/ut325f-download.bin"

    port = resolve_port("/dev/ttyUSB0")
    print("port %s, %d block(s), %.0f s" % (port, blocks, seconds))
    fd = open_serial(port)
    try:
        read_available(fd)
        started = time.time()
        os.write(fd, proto.build_frame(proto.cmd_read_records_payload(0, blocks)))
        buffer = bytearray()
        deadline = started + seconds
        while time.time() < deadline:
            ready, _, _ = select.select([fd], [], [], 0.2)
            if not ready:
                continue
            chunk = read_available(fd)
            if chunk:
                buffer.extend(chunk)
    finally:
        os.close(fd)

    with open(out, "wb") as fh:
        fh.write(bytes(buffer))
    print("%d bytes, %d sync marker(s) -> %s"
          % (len(buffer), buffer.count(proto.SYNC), out))
    for offset, frame in proto.parse_frames(bytes(buffer)):
        body = proto.frame_body(frame)
        print("  offset %5d  length %5d  type 0x%02x  checksum %s"
              % (offset, len(frame), body[0],
                 "ok" if proto.checksum_ok(frame) else "BAD"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
