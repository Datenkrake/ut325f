#!/usr/bin/env python3
"""Try the download right after stopping the recording.

The meter may only hand out its records when it is not recording any more.
The script repeats the whole sequence - stop the recording, wait, download -
so it catches an awake window.

Usage:
    python3 tools/spike_download_stop.py [seconds]
"""
import os
import sys
import time
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f.link.base import FrameBuffer
from ut325f.link.serial_link import open_serial, resolve_port


def main():
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 240.0
    port = resolve_port("/dev/ttyUSB0")
    print("port %s" % port)
    fd = open_serial(port)
    buffer = FrameBuffer()
    deadline = time.time() + seconds
    try:
        while time.time() < deadline:
            # stop the recording
            os.write(fd, proto.build_frame(bytes([proto.CMD_RECORDING, 0x00])))
            time.sleep(1.5)
            # the download
            os.write(fd, proto.build_frame(bytes.fromhex("32 00 00 00 02")))
            seen = Counter()
            until = min(deadline, time.time() + 8.0)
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
                    if body[0] != proto.RESP_MEASUREMENT:
                        print("   <- type 0x%02x len %d %s"
                              % (body[0], len(raw), raw[:14].hex(" ")))
            print("  %s  %s" % (time.strftime("%H:%M:%S"), dict(seen)))
    finally:
        os.close(fd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
