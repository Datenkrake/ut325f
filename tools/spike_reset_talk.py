#!/usr/bin/env python3
"""Does the factory reset make the meter talk?

The meter only sends a frame when the measurement changes, and its measure
mode is "max" - so a steady probe is silent, and the answers of the
commands wait with it.  The measure mode has no writable id: the factory
reset (0x3b) is the only way to change it.

This script sends the reset, reads the settings back and then waits - with
nothing happening - to see whether the meter answers a command on its own.

Usage:
    python3 tools/spike_reset_talk.py [seconds]
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f.link.base import FrameBuffer
from ut325f.link.serial_link import open_serial, resolve_port


def main():
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 90.0
    port = resolve_port("/dev/ttyUSB0")
    print("port %s" % port)
    fd = open_serial(port)
    buffer = FrameBuffer()
    def read(seconds=15.0, want=None):
        """Read the frames for a while and return the wanted ones."""
        out = []
        until = time.time() + seconds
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
                if want is None or body[0] == want:
                    out.append(body)
        return out

    try:
        print("--- the settings before the reset")
        for body in read(20.0, proto.RESP_SETTING):
            print("  %s" % body.hex(" "))
        if not buffer.bad_frames:
            pass

        print("--- the factory reset (0x3b)")
        os.write(fd, proto.build_frame(bytes([proto.CMD_RESET_SETTINGS])))
        time.sleep(3.0)

        print("--- the settings after the reset")
        for body in read(20.0, proto.RESP_SETTING):
            print("  %s" % body.hex(" "))

        print("--- now the meter gets %.0f s to say something by itself"
              % seconds)
        os.write(fd, proto.build_frame(bytes([proto.CMD_GET_RECORD_COUNT])))
        start = time.time()
        frames = 0
        answers = []
        while time.time() < start + seconds:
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
                    frames += 1
                    print("  +%5.1f s  a measurement frame" % (time.time() - start))
                else:
                    answers.append(body)
                    print("  +%5.1f s  ANSWER type 0x%02x  %s"
                          % (time.time() - start, body[0], body[1:].hex(" ")[:40]))
        print("  %d frame(s), %d answer(s) - the meter spoke %s"
              % (frames, len(answers),
                 "by itself" if answers else "not at all"))
    finally:
        os.close(fd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
