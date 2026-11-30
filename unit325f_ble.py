#!/usr/bin/env python3
"""Read the UT325F measurement stream over Bluetooth LE.

The meter pushes the same 56-byte measurement frames over BLE as it does over
USB, as notifications on characteristic ff02 of service ff12.

Usage:
    unit325f_ble.py [seconds]
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ut325f import protocol as proto
from ut325f.link.ble_link import BleLink


def decode_frame(frame):
    """Decode one measurement frame."""
    if len(frame) < 56 or frame[:2] != proto.SYNC:
        return None
    decoded = proto.decode_measurement(proto.frame_body(frame))
    decoded["ok"] = proto.checksum_ok(frame)
    return decoded


def main():
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 15.0
    link = BleLink()
    link.open_sync()
    for entry in link.session.subscribed:
        print("subscribed %s (handle 0x%04x)" % (entry["uuid"], entry["handle"]),
              flush=True)
    print("listening for %.0f s ..." % seconds, flush=True)

    stop_at = time.time() + seconds
    shown = 0
    total = 0
    while time.time() < stop_at:
        frame = link.next_frame(timeout=max(0.1, stop_at - time.time()))
        if frame is None:
            break
        total += 1
        decoded = decode_frame(frame)
        if decoded:
            ch = " ".join(f"T{i + 1} {v:8.3f}" for i, v in enumerate(decoded["ch"]))
            print("%s | aux %8.3f | %s%s"
                  % (ch, decoded["aux"],
                     " ".join("%02x" % s for s in decoded["status"]),
                     "" if decoded["ok"] else "  [bad checksum]"), flush=True)
            shown += 1
        else:
            print("raw %s" % frame.hex(" "), flush=True)
    link.close_sync()
    print("%d notifications, %d measurement frames" % (total, shown), flush=True)


if __name__ == "__main__":
    main()
