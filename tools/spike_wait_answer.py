#!/usr/bin/env python3
"""Wait for the answer of a command - and see what brings it.

The command is sent again and again; every answer is printed with the time
it arrived.  While the measurement is steady, the meter does not send
anything - and the answer of the command seems to wait for the next frame.

Usage:
    python3 tools/spike_wait_answer.py [command] [seconds]
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f.link.base import FrameBuffer
from ut325f.link.serial_link import open_serial, resolve_port


def main():
    command = int(sys.argv[1], 16) if len(sys.argv) > 1 else proto.CMD_GET_RECORD_COUNT
    seconds = float(sys.argv[2]) if len(sys.argv) > 2 else 120.0

    port = resolve_port("/dev/ttyUSB0")
    print("port %s  command 0x%02x  waiting %.0f s" % (port, command, seconds))
    fd = open_serial(port)
    buffer = FrameBuffer()
    deadline = time.time() + seconds
    sent_at = None
    try:
        while time.time() < deadline:
            os.write(fd, proto.build_frame(bytes([command])))
            sent_at = time.time()
            until = min(deadline, sent_at + 5.0)
            answered = False
            while time.time() < until and not answered:
                try:
                    chunk = os.read(fd, 4096)
                except BlockingIOError:
                    chunk = b""
                if not chunk:
                    time.sleep(0.02)
                    continue
                for raw in buffer.feed(chunk):
                    body = proto.frame_body(raw)
                    if body[0] == proto.RESP_MEASUREMENT:
                        print("  +%5.1f s  a measurement frame" % (time.time() - sent_at))
                    else:
                        print("  +%5.1f s  ANSWER type 0x%02x  %s"
                              % (time.time() - sent_at, body[0],
                                 body[1:].hex(" ")[:40]))
                        answered = True
            if not answered:
                print("  %s  no answer yet" % time.strftime("%H:%M:%S"))
    finally:
        os.close(fd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
