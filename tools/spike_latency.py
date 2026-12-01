#!/usr/bin/env python3
"""How long does the answer of a command take?

The command is sent once and the port is then read for a long time.  Every
frame is printed with the time it arrived, so the delay between the command
and its answer is measured - and the bursts in the stream are visible.

Usage:
    python3 tools/spike_latency.py [command] [seconds]
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f.link.base import FrameBuffer
from ut325f.link.serial_link import open_serial, resolve_port


def main():
    command = int(sys.argv[1], 16) if len(sys.argv) > 1 else proto.CMD_DEVICE_INFO
    seconds = float(sys.argv[2]) if len(sys.argv) > 2 else 120.0

    port = resolve_port("/dev/ttyUSB0")
    print("port %s  command 0x%02x" % (port, command))
    fd = open_serial(port)
    buffer = FrameBuffer()
    try:
        print("\n--- listening for %.0f s before the command" % 5.0)
        deadline = time.time() + 5.0
        while time.time() < deadline:
            try:
                chunk = os.read(fd, 4096)
            except BlockingIOError:
                chunk = b""
            if chunk:
                buffer.feed(chunk)

        sent = time.time()
        os.write(fd, proto.build_frame(bytes([command])))
        print("--- the command was sent at %s"
              % time.strftime("%H:%M:%S", time.localtime(sent)))

        deadline = time.time() + seconds
        frames = 0
        answers = 0
        while time.time() < deadline:
            try:
                chunk = os.read(fd, 4096)
            except BlockingIOError:
                chunk = b""
            except OSError as exc:
                print("  the port failed: %s" % exc)
                break
            if not chunk:
                time.sleep(0.02)
                continue
            for raw in buffer.feed(chunk):
                body = proto.frame_body(raw)
                age = time.time() - sent
                if body[0] == proto.RESP_MEASUREMENT:
                    frames += 1
                    if frames <= 3 or frames % 10 == 0:
                        print("  +%6.2f s  measurement frame %d" % (age, frames))
                else:
                    answers += 1
                    print("  +%6.2f s  ANSWER type 0x%02x  %s"
                          % (age, body[0], body[1:].hex(" ")[:40]))
        print("  %d frame(s), %d answer(s), %d corrupt frame(s)"
              % (frames, answers, buffer.bad_frames))
    finally:
        os.close(fd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
