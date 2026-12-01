#!/usr/bin/env python3
"""How reliable is the download: all blocks in one command or one at a time?

The meter answers the download command with one frame per block.  A block
frame is 1033 bytes, and the CH340 hands the data over in bursts and drops
bytes when the reader cannot keep up.  So a download that asks for all the
blocks in one command is at risk, while a download that asks for one block
at a time is not.

This script runs both ways, again and again, and reports how many blocks
arrived with a good checksum.

Usage:
    python3 tools/spike_download_reliability.py [rounds] [blocks]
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
    rounds = int(argv[0]) if argv else 10
    blocks = int(argv[1]) if len(argv) > 2 else 2

    port = resolve_port("/dev/ttyUSB0")
    print("port %s, %d round(s), %d block(s)" % (port, rounds, blocks))
    fd = open_serial(port)

    def ask(payload, seconds=8.0):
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

    def good_blocks(data):
        good = 0
        total = 0
        for _offset, frame in proto.parse_frames(data):
            body = proto.frame_body(frame)
            if body[0] == proto.RESP_RECORD_BLOCK:
                total += 1
                if proto.checksum_ok(frame):
                    good += 1
        return good, total

    def count():
        for _attempt in range(6):
            data = ask(bytes([proto.CMD_GET_RECORD_COUNT]), 4.0)
            for _offset, frame in proto.parse_frames(data):
                body = proto.frame_body(frame)
                if body[0] == proto.RESP_RECORD_COUNT and proto.checksum_ok(frame):
                    return proto.decode_record_count(body)
            time.sleep(0.5)
        return None

    stored = count()
    print("the meter holds %s record(s) -> %d block(s)"
          % (stored, proto.blocks_for(stored or 0)))

    all_at_once = 0
    one_at_a_time = 0
    for round_index in range(rounds):
        data = ask(proto.cmd_read_records_payload(0, blocks), 10.0)
        good, total = good_blocks(data)
        all_at_once += good

        good = 0
        for block in range(blocks):
            data = ask(proto.cmd_read_records_payload(block, 1), 10.0)
            block_good, _total = good_blocks(data)
            good += block_good
        one_at_a_time += good
        print("round %2d: all at once %d/%d, one at a time %d/%d"
              % (round_index + 1, all_at_once, blocks * round_index,
                 one_at_a_time, blocks * round_index), flush=True)

    print("\ntotal good blocks: all at once %d, one at a time %d (of %d each)"
          % (all_at_once, one_at_a_time, rounds * blocks))
    os.close(fd)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
