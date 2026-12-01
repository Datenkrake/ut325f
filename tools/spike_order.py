#!/usr/bin/env python3
"""Find out when the meter answers a command.

The meter answers some commands and ignores others, and sometimes the link
dies right after a command.  This script keeps **one** port open and walks
through the moments that could matter:

    1. a command right after the port was opened,
    2. the stream on its own,
    3. the same command again, after the stream has been running,
    4. the stream on its own for a long time.

Every step prints how many bytes and frames arrived, so the moment the link
dies is visible.

Usage:
    python3 tools/spike_order.py [command]
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f.link.base import FrameBuffer
from ut325f.link.serial_link import open_serial, resolve_port


def listen(fd, buffer, seconds, label):
    """Read the port and report what came in."""
    deadline = time.time() + seconds
    frames = 0
    answers = []
    total = 0
    while time.time() < deadline:
        try:
            chunk = os.read(fd, 4096)
        except BlockingIOError:
            chunk = b""
        except OSError as exc:
            print("  %s: the port failed: %s" % (label, exc))
            break
        if chunk:
            total += len(chunk)
            for raw in buffer.feed(chunk):
                body = proto.frame_body(raw)
                if body[0] == proto.RESP_MEASUREMENT:
                    frames += 1
                else:
                    answers.append(body)
                    print("    <- answer type 0x%02x  %s"
                          % (body[0], body[1:].hex(" ")[:60]))
        else:
            time.sleep(0.02)
    print("  %s: %d byte(s), %d frame(s), %d answer(s), %d corrupt"
          % (label, total, frames, len(answers), buffer.bad_frames))
    return frames, answers


def main():
    command = int(sys.argv[1], 16) if len(sys.argv) > 1 else proto.CMD_DEVICE_INFO
    port = resolve_port("/dev/ttyUSB0")
    print("port %s  command 0x%02x" % (port, command))
    fd = open_serial(port)
    buffer = FrameBuffer()
    try:
        print("\n--- 1. the command right after the port was opened")
        os.write(fd, proto.build_frame(bytes([command])))
        listen(fd, buffer, 10.0, "after the first command")

        print("\n--- 2. the stream on its own")
        listen(fd, buffer, 20.0, "the stream")

        print("\n--- 3. the same command again")
        os.write(fd, proto.build_frame(bytes([command])))
        listen(fd, buffer, 10.0, "after the second command")

        print("\n--- 4. the stream on its own, for a long time")
        listen(fd, buffer, 60.0, "the stream")
    finally:
        os.close(fd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
