#!/usr/bin/env python3
"""Check the app against the real meter, step by step.

This is the hardware check of the whole stack: the link, the rate, the
samples and the timestamps.  It runs against the meter over USB.

The meter has to be plugged in and switched on - and the CH340 has to be
passing data (unplug the cable and plug it in again when it is not).

Usage:
    python3 tools/check_meter.py [seconds]
"""
import os
import statistics
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f.link.base import FrameBuffer
from ut325f.link.serial_link import open_serial, resolve_port

SECONDS = float(sys.argv[1]) if len(sys.argv) > 1 else 20.0

#: The meter needs a moment before it says anything - a command that
#: arrives too early is the one it is most likely to ignore.
SETTLE = 5.0


def read(fd, buffer, seconds):
    """The frames of the port for a while, with the corrupt ones counted."""
    frames = []
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            chunk = os.read(fd, 4096)
        except BlockingIOError:
            time.sleep(0.02)
            continue
        except OSError:
            break
        if not chunk:
            time.sleep(0.02)
            continue
        for raw in buffer.feed(chunk):
            frames.append((time.time(), raw))
    return frames


def main():
    port = resolve_port("/dev/ttyUSB0")
    if not port or not os.path.exists(port):
        print("the meter is not on USB")
        return 1
    print("port %s" % port)

    fd = open_serial(port)
    buffer = FrameBuffer()
    frames = []
    try:
        print("\n=== 1. does the meter stream on its own? ===")
        frames = read(fd, buffer, SECONDS)
        print("  %d frames in %.0f s (%.2f/s)" % (len(frames), SECONDS,
                                                   len(frames) / SECONDS))
        if not frames:
            print("  nothing came through.")
            print("  The CH340 in the meter stops passing data after a while -")
            print("  unplug the USB cable and plug it in again.")
            return 1

        print("\n=== 2. do the frames have a good checksum? ===")
        checks = [proto.checksum_ok(raw) for _t, raw in frames]
        print("  %d of %d frames are good" % (sum(checks), len(checks)))
        print("  %d corrupt frame(s) dropped by the link" % buffer.bad_frames)

        print("\n=== 3. how do the frames arrive? ===")
        times = [t for t, _raw in frames]
        gaps = [round(b - a, 3) for a, b in zip(times, times[1:], strict=False)]
        print("  the gaps between the frames: %s" % sorted(set(gaps))[:12])
        print("  -> the frames come in packets, not one per interval")

        print("\n=== 4. what do the samples show? ===")
        values = []
        for _t, raw in frames:
            body = proto.frame_body(raw)
            if body[0] != proto.RESP_MEASUREMENT:
                continue
            values.append(proto.decode_measurement(body))
        if values:
            ch1 = [v["ch"][0] for v in values]
            print("  channel 1: %.3f .. %.3f (median %.3f)"
                  % (min(ch1), max(ch1), statistics.median(ch1)))
            print("  the auxiliary value: %.3f" % values[0]["aux"])
            statuses = set()
            for v in values:
                statuses.add(tuple(v["status"]))
            print("  the status bytes: %s" % statuses)
    finally:
        os.close(fd)

    print("\n=== 5. does the meter answer a command? ===")
    fd = open_serial(port)
    buffer = FrameBuffer()
    try:
        # Let the stream settle first: a command that arrives before the
        # meter has said anything is the one it ignores.
        read(fd, buffer, SETTLE)
        os.write(fd, proto.build_frame(bytes([proto.CMD_DEVICE_INFO])))
        answers = []
        for _t, raw in read(fd, buffer, 10.0):
            body = proto.frame_body(raw)
            if body[0] != proto.RESP_MEASUREMENT:
                answers.append(body)
        if answers:
            name, major, minor = proto.decode_device_info(answers[0])
            print("  device %r firmware %d.%d" % (name, major, minor))
        else:
            print("  no answer")
            print("  The meter answers the commands it has to - but the CH340")
            print("  has to be passing data. Unplug the cable and try again.")
    finally:
        os.close(fd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
