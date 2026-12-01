#!/usr/bin/env python3
"""How large may the download burst be before the link loses bytes?

The meter answers the download command with one frame per block, and a block
frame is 1033 bytes.  The CH340 hands the data over in bursts and loses bytes
when the burst is too large.  This script asks for a growing number of blocks
in a single command and counts the frames that survive the checksum.

Usage:
    python3 tools/spike_burst_size.py [rounds]
"""
import os
import select
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f.link.serial_link import open_serial, resolve_port


def read_available(fd):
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
    rounds = int(argv[0]) if argv else 3

    port = resolve_port("/dev/ttyUSB0")
    print("port %s, %d round(s)" % (port, rounds))
    fd = open_serial(port)

    def ask(payload, seconds=25.0):
        read_available(fd)
        os.write(fd, proto.build_frame(payload))
        buffer = bytearray()
        deadline = time.time() + seconds
        while time.time() < deadline:
            ready, _, _ = select.select([fd], [], [], 0.05)
            if not ready:
                continue
            chunk = read_available(fd)
            if chunk:
                buffer.extend(chunk)
        return bytes(buffer)

    for blocks in (1, 2, 4, 8, 16, 40):
        good = total = 0
        for _round in range(rounds):
            data = ask(proto.cmd_read_records_payload(0, blocks))
            for _offset, frame in proto.parse_frames(data):
                body = proto.frame_body(frame)
                if body[0] == proto.RESP_RECORD_BLOCK:
                    total += 1
                    if proto.checksum_ok(frame):
                        good += 1
        print("%2d block(s) per command: %d of %d frame(s) had a good checksum"
              % (blocks, good, total), flush=True)
    os.close(fd)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
