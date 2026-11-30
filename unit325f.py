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
import struct
import sys
import termios
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import unit325f_protocol as proto

DEFAULT_PORT = "/dev/ttyUSB0"
BAUD = 115200
FRAME_LEN = 56
SYNC = proto.SYNC


# --------------------------------------------------------------- serial port


def open_serial(port, baud=BAUD):
    """Open a serial port with stdlib termios (no pyserial needed)."""
    fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        attrs = termios.tcgetattr(fd)
        speed = getattr(termios, f"B{baud}")
        iflag, oflag, cflag, lflag, ispeed, ospeed, cc = attrs
        iflag &= ~(termios.IGNBRK | termios.BRKINT | termios.PARMRK
                   | termios.ISTRIP | termios.INLCR | termios.IGNCR
                   | termios.ICRNL | termios.IXON)
        oflag &= ~termios.OPOST
        cflag &= ~(termios.CSIZE | termios.PARENB | termios.CSTOPB)
        cflag |= termios.CS8 | termios.CREAD | termios.CLOCAL
        attrs = [iflag, oflag, cflag, lflag, speed, speed, cc]
        termios.tcsetattr(fd, termios.TCSANOW, attrs)
        termios.tcflush(fd, termios.TCIFLUSH)
    except Exception:
        os.close(fd)
        raise
    return fd


def read_frames(fd, stop_at=None):
    """Yield complete frames as they arrive.

    The USB link occasionally drops or repeats a byte, which corrupts one
    frame and leaves the stream misaligned. A frame is only accepted when its
    checksum matches; otherwise the reader resynchronises on the next sync.
    """
    buf = bytearray()
    while stop_at is None or time.time() < stop_at:
        try:
            chunk = os.read(fd, 4096)
        except BlockingIOError:
            time.sleep(0.02)
            continue
        if not chunk:
            time.sleep(0.02)
            continue
        buf.extend(chunk)
        while True:
            idx = buf.find(SYNC)
            if idx < 0:
                buf.clear()
                break
            if idx:
                del buf[:idx]
            if len(buf) < 4:
                break
            length = struct.unpack(">H", buf[2:4])[0]
            end = 4 + length
            if len(buf) < end:
                break
            frame = bytes(buf[:end])
            if not proto.checksum_ok(frame):
                # corrupt frame: drop it and resync on the next one
                del buf[:2]
                continue
            del buf[:end]
            yield frame


# --------------------------------------------------------------- decoding


def decode(frame):
    """Decode one measurement frame."""
    decoded = proto.decode_measurement(proto.frame_body(frame))
    decoded["ok"] = proto.checksum_ok(frame)
    return decoded


def show(decoded):
    ch = " ".join(f"T{i + 1} {v:8.3f}" for i, v in enumerate(decoded["ch"]))
    flag = "" if decoded["ok"] else "  [checksum bad]"
    return f"{ch} C | aux {decoded['aux']:8.3f}{flag}"


# --------------------------------------------------------------- BLE


def stream_ble(seconds, as_csv):
    import dbus
    from dbus.mainloop.glib import DBusGMainLoop
    from gi.repository import GLib

    address = "40:00:00:00:00:00"
    DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    manager = dbus.Interface(bus.get_object("org.bluez", "/"),
                              "org.freedesktop.DBus.ObjectManager")

    def props(path, iface):
        obj = bus.get_object("org.bluez", path)
        return dbus.Interface(obj, "org.freedesktop.DBus.Properties").GetAll(iface)

    device_path = None
    for path, p in manager.GetManagedObjects().items():
        if "org.bluez.Device1" in p and \
                str(p["org.bluez.Device1"].get("Address", "")).upper() == address.upper():
            device_path = path
            break
    if not device_path:
        sys.exit(f"device {address} not known to BlueZ")

    def connected():
        return manager.GetManagedObjects()[device_path]["org.bluez.Device1"].get("Connected")

    if not connected():
        d = dbus.Interface(bus.get_object("org.bluez", device_path), "org.bluez.Device1")
        try:
            d.Connect(timeout=15)
        except dbus.DBusException:
            pass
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

    for path in sorted(manager.GetManagedObjects()):
        if path.startswith(device_path + "/service") and "/char" in path and "/desc" not in path:
            ch = props(path, "org.bluez.GattCharacteristic1")
            flags = [str(f) for f in ch.get("Flags", [])]
            if "notify" in flags or "indicate" in flags:
                bus.add_signal_receiver(on_value,
                                        signal_name="PropertiesChanged",
                                        dbus_interface="org.freedesktop.DBus.Properties",
                                        path=path,
                                        path_keyword="path")
                dbus.Interface(bus.get_object("org.bluez", path),
                               "org.bluez.GattCharacteristic1").StartNotify()

    stream = bytearray()
    stop_at = time.time() + seconds if seconds else None
    while stop_at is None or time.time() < stop_at:
        loop = GLib.MainLoop()
        GLib.timeout_add(500, loop.quit)
        loop.run()
        stream.extend(b"".join(frames))
        frames.clear()
        while True:
            idx = stream.find(SYNC)
            if idx < 0:
                stream.clear()
                break
            if idx:
                del stream[:idx]
            if len(stream) < 4:
                break
            length = struct.unpack(">H", stream[2:4])[0]
            end = 4 + length
            if len(stream) < end:
                break
            frame = bytes(stream[:end])
            del stream[:end]
            decoded = decode(frame)
            if as_csv:
                ch = decoded["ch"]
                print(f"{time.time():.3f},{ch[0]:.4f},{ch[1]:.4f},{ch[2]:.4f},{ch[3]:.4f},"
                      f"{decoded['aux']:.4f}", flush=True)
            else:
                print(show(decoded), flush=True)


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
            decoded = decode(frame)
            if args.csv:
                ch = decoded["ch"]
                print(f"{time.time():.3f},{ch[0]:.4f},{ch[1]:.4f},{ch[2]:.4f},{ch[3]:.4f},"
                      f"{decoded['aux']:.4f}", flush=True)
            else:
                print(show(decoded), flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        os.close(fd)


if __name__ == "__main__":
    main()
