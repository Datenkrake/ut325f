#!/usr/bin/env python3
"""Diagnose why the meter stops answering commands.

The script keeps **one** port open and walks through the whole picture:

1. it listens and counts the measurement frames (is the meter streaming?),
2. it waits for the stream to settle, then sends a command (does it answer?),
3. it sends the same command again and again (does it answer every time?),
4. it prints every frame that arrives around a command, with the time.

Everything happens on the same port, so the answers can be told apart from
"the meter only ever answers the first command on a fresh port".

Usage:
    python3 tools/spike_diag.py [command] [repeats] [wait] [settle]
"""
import os
import select
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f.link.serial_link import open_serial, resolve_port


def drain(fd, seconds, label=""):
    """Read the port for a while and report what came in."""
    deadline = time.time() + seconds
    measurements = 0
    answers = []
    raw_bytes = 0
    while time.time() < deadline:
        ready, _, _ = select.select([fd], [], [], 0.2)
        if not ready:
            continue
        chunk = os.read(fd, 4096)
        if not chunk:
            continue
        raw_bytes += len(chunk)
        for _offset, frame in proto.parse_frames(chunk):
            body = proto.frame_body(frame)
            if not proto.checksum_ok(frame):
                print("    <- CORRUPT frame %s" % frame.hex(" "))
                continue
            if body[0] == proto.RESP_MEASUREMENT:
                measurements += 1
            else:
                answers.append(body)
                print("    <- answer type 0x%02x  %s"
                      % (body[0], body[1:].hex(" ")[:60]))
    print("  %s: %d byte(s), %d measurement frame(s), %d answer(s)"
          % (label, raw_bytes, measurements, len(answers)))
    return measurements, answers


def main():
    command = int(sys.argv[1], 16) if len(sys.argv) > 1 else proto.CMD_DEVICE_INFO
    repeats = int(sys.argv[2]) if len(sys.argv) > 2 else 3
    wait = float(sys.argv[3]) if len(sys.argv) > 3 else 6.0
    settle = float(sys.argv[4]) if len(sys.argv) > 4 else 20.0

    port = resolve_port("/dev/ttyUSB0")
    print("port %s  command 0x%02x  %d repeat(s)  %.0f s each  %.0f s settle"
          % (port, command, repeats, wait, settle))
    fd = open_serial(port)
    try:
        print("\n--- 1. does the meter stream on its own?")
        drain(fd, settle, "before the first command")

        for index in range(repeats):
            print("\n--- 2.%d  command 0x%02x" % (index + 1, command))
            os.write(fd, proto.build_frame(bytes([command])))
            drain(fd, wait, "after command %d" % (index + 1))
    finally:
        os.close(fd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
