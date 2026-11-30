#!/usr/bin/env python3
"""Count the frames that really arrive on the wire.

The app sees the samples in bursts, not one per second.  This script reads
the raw bytes and counts them: the sync markers, the frames with a good
checksum and the frames with a broken one.  That tells apart "the meter
sends them in bursts" from "the reader drops them".

Usage:
    python3 tools/spike_rate.py [seconds]
"""
import os
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f.link.serial_link import open_serial, resolve_port


def main():
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 10.0
    port = resolve_port("/dev/ttyUSB0")
    print("port %s" % port)
    fd = open_serial(port)

    buffer = bytearray()
    total = 0
    syncs = 0
    good = 0
    bad = 0
    lengths = {}
    start = time.time()
    times = []

    while time.time() - start < seconds:
        try:
            chunk = os.read(fd, 4096)
        except BlockingIOError:
            time.sleep(0.01)
            continue
        if not chunk:
            time.sleep(0.01)
            continue
        total += len(chunk)
        buffer.extend(chunk)
        while True:
            index = buffer.find(proto.SYNC)
            if index < 0:
                if len(buffer) > 1:
                    del buffer[:-1]
                break
            syncs += 1
            if index:
                del buffer[:index]
            if len(buffer) < 4:
                break
            length = struct.unpack_from(">H", buffer, 2)[0]
            if length < 2 or length > 4096:
                del buffer[:2]
                bad += 1
                continue
            end = 4 + length
            if len(buffer) < end:
                break
            frame = bytes(buffer[:end])
            del buffer[:end]
            lengths[length] = lengths.get(length, 0) + 1
            if proto.checksum_ok(frame):
                good += 1
                times.append(time.time())
            else:
                bad += 1

    elapsed = time.time() - start
    os.close(fd)

    print("read %d bytes in %.1f s (%.0f bytes/s)" % (total, elapsed, total / elapsed))
    print("sync markers: %d" % syncs)
    print("good frames:  %d  (%.2f/s)" % (good, good / elapsed))
    print("bad frames:   %d" % bad)
    print("frame lengths: %s" % sorted(lengths.items(), key=lambda kv: -kv[1])[:6])
    if len(times) > 2:
        gaps = [round(b - a, 3) for a, b in zip(times, times[1:], strict=False)]
        from collections import Counter
        print("gaps between the good frames: %s" % Counter(gaps).most_common(8))
    return 0


if __name__ == "__main__":
    sys.exit(main())
