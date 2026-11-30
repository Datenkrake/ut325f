#!/usr/bin/env python3
"""Stream readings from a UNI-T UT325F thermocouple meter.

The meter pushes one 56-byte frame per second over the USB serial link
(CH340, 115200 8N1) and over Bluetooth LE. Both carry the same frames:

    [0:2]   aa 55              sync
    [2:4]   uint16 big endian  number of bytes after this field (52)
    [4]     0x01               frame type: measurement
    [5:9]   float32 LE         channel 1
    [9:13]  float32 LE         channel 2
    [13:17] float32 LE         channel 3
    [17:21] float32 LE         channel 4
    [21:25] per-channel status bytes
    [25:45] the same four channel values again
    [45:49] float32 LE         auxiliary value
    [49:54] reserved
    [54:56] uint16 big endian  checksum: (sum of bytes[0:54]) & 0xffff

Usage:
    unit325f.py                 stream over USB serial
    unit325f.py --csv           stream as CSV
    unit325f.py --ble           stream over Bluetooth LE
    unit325f.py --seconds 30    stop after 30 s (default: until ctrl-c)
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ut325f import protocol as proto
from ut325f.link.serial_link import DEFAULT_PORT, open_serial, read_frames


def decode(frame):
    """Decode one measurement frame."""
    decoded = proto.decode_measurement(proto.frame_body(frame))
    decoded["ok"] = proto.checksum_ok(frame)
    return decoded


def show(decoded):
    ch = " ".join(f"T{i + 1} {v:8.3f}" for i, v in enumerate(decoded["ch"]))
    flag = "" if decoded["ok"] else "  [checksum bad]"
    return f"{ch} C | aux {decoded['aux']:8.3f}{flag}"


def print_sample(decoded, as_csv):
    """Print one decoded frame."""
    if as_csv:
        ch = decoded["ch"]
        print(f"{time.time():.3f},{ch[0]:.4f},{ch[1]:.4f},{ch[2]:.4f},{ch[3]:.4f},"
              f"{decoded['aux']:.4f}", flush=True)
    else:
        print(show(decoded), flush=True)


def stream_ble(seconds, as_csv):
    """Stream the frames over Bluetooth LE."""
    from ut325f.link.ble_link import BleLink

    link = BleLink()
    link.open_sync()
    print("listening on %s ..." % link.address, flush=True)
    stop_at = time.time() + seconds if seconds else None
    shown = 0
    try:
        while stop_at is None or time.time() < stop_at:
            frame = link.next_frame(timeout=1.0)
            if frame is None:
                continue
            print_sample(decode(frame), as_csv)
            shown += 1
    finally:
        link.close_sync()
    print("%d measurement frames" % shown, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", default=DEFAULT_PORT, help="serial port")
    parser.add_argument("--ble", action="store_true", help="stream over Bluetooth LE")
    parser.add_argument("--csv", action="store_true", help="output CSV")
    parser.add_argument("--seconds", type=float, default=0.0, help="stop after N seconds")
    args = parser.parse_args()

    if args.ble:
        stream_ble(args.seconds, args.csv)
        return

    fd = open_serial(args.port)
    try:
        if args.csv:
            print("time,ch1,ch2,ch3,ch4,aux")
        stop_at = time.time() + args.seconds if args.seconds else None
        for frame in read_frames(fd, stop_at):
            print_sample(decode(frame), args.csv)
    except KeyboardInterrupt:
        pass
    finally:
        os.close(fd)


if __name__ == "__main__":
    main()
