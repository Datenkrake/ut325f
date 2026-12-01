#!/usr/bin/env python3
"""Listen to the meter without sending anything.

The CH340 in the meter stops passing data after a while.  This script only
listens - it never writes a byte - and reports how many frames arrive per
slice of ten seconds.  That tells the two cases apart:

* the stream stays good for minutes  -> the commands are what break it,
* the stream dies after a while      -> the CH340 stops on its own.

Usage:
    python3 tools/spike_listen.py [seconds]
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f.link.base import FrameBuffer
from ut325f.link.serial_link import open_serial, resolve_port

SLICE = 10.0


def main():
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 120.0
    port = resolve_port("/dev/ttyUSB0")
    print("port %s  listening for %.0f s (nothing is sent)" % (port, seconds))
    fd = open_serial(port)
    buffer = FrameBuffer()
    started = time.time()
    deadline = started + seconds
    slice_end = started + SLICE
    frames = 0
    total = 0
    try:
        while time.time() < deadline:
            try:
                chunk = os.read(fd, 4096)
            except BlockingIOError:
                chunk = b""
            except OSError as exc:
                print("  the port failed: %s" % exc)
                break
            if chunk:
                total += len(chunk)
                for _raw in buffer.feed(chunk):
                    frames += 1
            if time.time() >= slice_end:
                print("  %6.1f s: %d frame(s) so far, %d byte(s), "
                      "%d corrupt frame(s)"
                      % (time.time() - started, frames, total,
                         buffer.bad_frames))
                slice_end += SLICE
            else:
                time.sleep(0.02)
    finally:
        os.close(fd)
    print("  %d frame(s), %d byte(s), %d corrupt frame(s) in total"
          % (frames, total, buffer.bad_frames))
    return 0


if __name__ == "__main__":
    sys.exit(main())
