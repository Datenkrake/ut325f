#!/usr/bin/env python3
"""Check the Bluetooth side: can the app find and read a meter over BLE?

The meter only advertises over Bluetooth when its own Bluetooth is switched
on - and that setting can only be changed over USB.  So the BLE link can
only be tested with a meter whose Bluetooth is on.

This script does the whole BLE handshake and reports every step, so a
failure says where it failed.

Usage:
    python3 tools/check_ble.py [address]
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f.link.ble_link import BleLink, find_meter, scan_devices


def main():
    address = sys.argv[1] if len(sys.argv) > 1 else None

    print("=== the meters BlueZ knows about ===")
    devices = scan_devices()
    meters = [d for d in devices
              if d["name"].upper().startswith("UT325F")]
    for device in devices:
        marker = " <- the meter" if device in meters else ""
        print("  %s  %s%s" % (device["address"], device["name"], marker))
    if not meters:
        print("\n  no meter in the list.")
        print("  The meter only advertises when its own Bluetooth is on - that")
        print("  setting is changed over USB (the known state turns it on).")

    if not address:
        address = find_meter()
    if not address:
        print("\nno address found - nothing to connect to")
        return 1

    print("\n=== connecting to %s ===" % address)
    link = BleLink(address)
    try:
        link.open_sync()
    except Exception as exc:
        print("  failed: %s" % exc)
        return 1

    try:
        for entry in link.session.subscribed:
            print("  subscribed %s (handle 0x%04x)"
                  % (entry["uuid"], entry["handle"]))
        print("\n=== listening for 20 s ===")
        frames = 0
        measurements = 0
        deadline = time.time() + 20
        while time.time() < deadline:
            frame = link.next_frame(timeout=1.0)
            if frame is None:
                continue
            frames += 1
            body = frame[4:5]
            if body == b"\x01":
                measurements += 1
                if measurements <= 3:
                    print("  <- a measurement frame")
        print("\n  %d frames, %d of them measurements" % (frames, measurements))
        if not frames:
            print("  the meter sent nothing.")
            print("  The k3s notes say the same: on the Pi the BLE link did not")
            print("  deliver any frames either.")
    finally:
        link.close_sync()
    return 0


if __name__ == "__main__":
    sys.exit(main())
