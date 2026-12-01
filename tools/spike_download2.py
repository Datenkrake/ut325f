#!/usr/bin/env python3
"""Download the stored records from a meter that sleeps.

The meter sleeps when nothing happens: it sends no frames and it answers no
commands.  A change of the measurement (or a key press) wakes it up for a
moment - and then it answers everything that is waiting.

So the command is simply sent again and again until it is answered.

Usage:
    python3 tools/spike_download2.py [seconds]
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f.link.base import FrameBuffer
from ut325f.link.serial_link import open_serial, resolve_port


def main():
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 180.0
    port = resolve_port("/dev/ttyUSB0")
    print("port %s" % port)
    fd = open_serial(port)
    buffer = FrameBuffer()
    deadline = time.time() + seconds
    blocks = {}
    count = None
    try:
        while time.time() < deadline:
            # 1. the record count, until it is answered
            if count is None:
                os.write(fd, proto.build_frame(bytes([proto.CMD_GET_RECORD_COUNT])))
                until = min(deadline, time.time() + 4.0)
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
                        if body[0] == proto.RESP_RECORD_COUNT:
                            count = proto.decode_record_count(body)
                            print("  the meter holds %d record(s)" % count)
                            break
                if count is None:
                    print("  %s  still waiting for the record count"
                          % time.strftime("%H:%M:%S"))
                    continue

            # 2. the download, until the meter says it is finished
            total = proto.blocks_for(count)
            os.write(fd, proto.build_frame(
                proto.cmd_read_records_payload(0, total)))
            until = min(deadline, time.time() + 8.0)
            done = False
            while time.time() < until and not done:
                try:
                    chunk = os.read(fd, 4096)
                except BlockingIOError:
                    chunk = b""
                if not chunk:
                    time.sleep(0.02)
                    continue
                for raw in buffer.feed(chunk):
                    body = proto.frame_body(raw)
                    if body[0] == proto.RESP_RECORD_BLOCK:
                        records = protocol_records(body)
                        if records:
                            blocks[records[0]["block"]] = records
                            print("  block %d arrived (%d blocks so far)"
                                  % (records[0]["block"], len(blocks)))
                    elif body[0] == proto.RESP_FINISHED:
                        print("  the meter says it is finished")
                        done = True
                    elif body[0] != proto.RESP_MEASUREMENT:
                        print("  frame type 0x%02x" % body[0])
            if done:
                break
            print("  %s  %d of %d block(s) so far"
                  % (time.strftime("%H:%M:%S"), len(blocks), total))
    finally:
        os.close(fd)
    print("the blocks that arrived: %s" % sorted(blocks))
    records = [r for index in sorted(blocks) for r in blocks[index]]
    print("the records: %d, with a good checksum: %d"
          % (len(records), sum(1 for r in records if r["checksum_ok"])))
    return 0


def protocol_records(body):
    try:
        return proto.decode_record_block(body)
    except ValueError:
        return None


if __name__ == "__main__":
    sys.exit(main())
