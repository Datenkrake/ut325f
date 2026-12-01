#!/usr/bin/env python3
"""Send the same command over and over and watch what comes back.

The meter answers some commands and ignores others.  This script sends the
command every few seconds on one port and prints, for every round, how many
measurement frames arrived and whether the command was answered.

Usage:
    python3 tools/spike_pulse.py [command] [rounds] [gap]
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
    rounds = int(sys.argv[2]) if len(sys.argv) > 2 else 12
    gap = float(sys.argv[3]) if len(sys.argv) > 3 else 10.0

    port = resolve_port("/dev/ttyUSB0")
    print("port %s  command 0x%02x  %d round(s) every %.0f s"
          % (port, command, rounds, gap))
    fd = open_serial(port)
    buffer = FrameBuffer()
    try:
        for index in range(rounds):
            started = time.time()
            os.write(fd, proto.build_frame(bytes([command])))
            deadline = started + gap
            frames = 0
            answers = []
            total = 0
            while time.time() < deadline:
                try:
                    chunk = os.read(fd, 4096)
                except BlockingIOError:
                    chunk = b""
                except OSError as exc:
                    print("  the port failed: %s" % exc)
                    return 1
                if chunk:
                    total += len(chunk)
                    for raw in buffer.feed(chunk):
                        body = proto.frame_body(raw)
                        if body[0] == proto.RESP_MEASUREMENT:
                            frames += 1
                        else:
                            answers.append(body)
                else:
                    time.sleep(0.02)
            print("  round %2d at %s: %d byte(s), %d frame(s), %d answer(s)"
                  % (index + 1, time.strftime("%H:%M:%S", time.localtime(started)),
                     total, frames, len(answers)))
            for body in answers:
                print("      <- type 0x%02x  %s" % (body[0], body[1:].hex(" ")[:60]))
    finally:
        os.close(fd)
    print("  %d corrupt frame(s) in total" % buffer.bad_frames)
    return 0


if __name__ == "__main__":
    sys.exit(main())
