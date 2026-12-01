#!/usr/bin/env python3
"""Try to find a structure in the bytes the meter sends for a download.

The meter answers the download command (0x32) with a blob that has no sync
marker.  This script brute-forces the framing: it looks for any sync marker,
any length field and any checksum that fits, so the structure of the answer
can be found without guessing.

Usage:
    python3 tools/spike_analyse_blob.py FILE.bin
"""
import os
import struct
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto


def checksum_of(frame):
    return sum(frame[:-2]) & 0xFFFF


def find_frames(data):
    """Every (offset, sync, length) whose checksum fits, whatever the sync."""
    hits = []
    for i in range(len(data) - 4):
        for sync_len in (1, 2, 3):
            if i + 2 + sync_len + 2 > len(data):
                continue
            sync = data[i:i + sync_len]
            length = struct.unpack_from(">H", data, i + sync_len)[0]
            if length < 2 or length > 4096:
                continue
            end = i + sync_len + 2 + length
            if end > len(data):
                continue
            frame = data[i:end]
            got = struct.unpack_from(">H", frame, len(frame) - 2)[0]
            if got == checksum_of(frame):
                hits.append((i, sync, length, frame))
    return hits


def main(argv):
    path = argv[0] if argv else "/tmp/kilo/dl_a0.bin"
    data = open(path, "rb").read()
    print("%s: %d bytes" % (path, len(data)))
    print(data.hex(" "))

    print("\nframes with any sync marker:")
    for offset, sync, length, frame in find_frames(data):
        print("  offset %4d  sync %s  length %4d  %s"
              % (offset, sync.hex(" "), length, frame[:24].hex(" ")))

    print("\nbyte histogram:")
    for value, count in Counter(data).most_common():
        print("  0x%02x  %d" % (value, count))

    # The record checksum of the protocol: does the blob hold records?
    print("\nrecord windows (32 bytes) with a good checksum:")
    for offset in range(max(0, len(data) - 31)):
        window = data[offset:offset + 32]
        if len(window) == 32 and proto.record_checksum_ok(window):
            print("  offset %4d  %s" % (offset, window.hex(" ")))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
