#!/usr/bin/env python3
"""Read the UT325F measurement stream over Bluetooth LE.

The meter pushes the same 56-byte measurement frames over BLE as it does over
USB, as notifications on characteristic ff02 of service ff12.

Usage:
    unit325f_ble.py [seconds]
"""
import struct
import sys
import time

import dbus
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib

ADDRESS = "40:00:00:00:00:00"
SYNC = b"\xaa\x55"


def decode_frame(frame):
    """Decode one measurement frame."""
    if len(frame) < 56 or frame[:2] != SYNC:
        return None
    f = lambda off: struct.unpack("<f", frame[off:off + 4])[0]
    ok = struct.unpack(">H", frame[54:56])[0] == sum(frame[:54]) & 0xFFFF
    return {
        "ch": [f(5), f(9), f(13), f(17)],
        "status": frame[21:25],
        "aux": f(45),
        "ok": ok,
    }


def main():
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 15.0
    DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    manager = dbus.Interface(bus.get_object("org.bluez", "/"),
                              "org.freedesktop.DBus.ObjectManager")

    device_path = None
    for path, props in manager.GetManagedObjects().items():
        if "org.bluez.Device1" in props and \
                str(props["org.bluez.Device1"].get("Address", "")).upper() == ADDRESS.upper():
            device_path = path
            break
    if not device_path:
        sys.exit("device %s not known to BlueZ" % ADDRESS)

    def connected():
        return manager.GetManagedObjects()[device_path]["org.bluez.Device1"].get("Connected")

    if not connected():
        dev = dbus.Interface(bus.get_object("org.bluez", device_path), "org.bluez.Device1")
        try:
            dev.Connect(timeout=15)
        except dbus.DBusException as exc:
            print("connect: %s" % exc, flush=True)
        for _ in range(75):
            time.sleep(0.2)
            if connected():
                break
    if not connected():
        sys.exit("could not connect over BLE")

    frames = []

    def on_value(interface, changed, invalidated, path=None):
        if changed and "Value" in changed:
            frames.append(bytes(changed["Value"]))

    subscribed = []
    for path in sorted(manager.GetManagedObjects()):
        if path.startswith(device_path + "/service") and "/char" in path and "/desc" not in path:
            obj = bus.get_object("org.bluez", path)
            ch = dbus.Interface(obj, "org.freedesktop.DBus.Properties").GetAll(
                "org.bluez.GattCharacteristic1")
            flags = [str(f) for f in ch.get("Flags", [])]
            if "notify" in flags or "indicate" in flags:
                bus.add_signal_receiver(on_value,
                                        signal_name="PropertiesChanged",
                                        dbus_interface="org.freedesktop.DBus.Properties",
                                        path=path,
                                        path_keyword="path")
                try:
                    dbus.Interface(obj, "org.bluez.GattCharacteristic1").StartNotify()
                    subscribed.append(str(ch.get("UUID")))
                    print("subscribed %s (handle 0x%04x)"
                          % (ch.get("UUID"), int(ch.get("Handle", 0))), flush=True)
                except dbus.DBusException as exc:
                    print("  StartNotify failed: %s" % exc, flush=True)

    print("listening for %.0f s ..." % seconds, flush=True)
    loop = GLib.MainLoop()
    GLib.timeout_add(int(seconds * 1000), loop.quit)
    loop.run()

    shown = 0
    for raw in frames:
        decoded = decode_frame(raw)
        if decoded:
            ch = " ".join("T%d %8.3f" % (i + 1, v) for i, v in enumerate(decoded["ch"]))
            print("%s | aux %8.3f | %s%s"
                  % (ch, decoded["aux"],
                     " ".join("%02x" % s for s in decoded["status"]),
                     "" if decoded["ok"] else "  [bad checksum]"), flush=True)
            shown += 1
        else:
            print("raw %s" % raw.hex(" "), flush=True)
    print("%d notifications, %d measurement frames" % (len(frames), shown), flush=True)


if __name__ == "__main__":
    main()
