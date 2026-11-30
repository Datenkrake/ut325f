#!/usr/bin/env python3
"""Bring the UT325F back into a sane state and make it measure every second.

The meter can end up in a state where it shows a clock badge and a difference
mode instead of live readings, and stops pushing measurement frames. The
vendor's own app recovers from that with a settings reset that keeps the
stored records, and the sampling interval is a separate setting.

Sequence used (all confirmed against the vendor app):

    0x30            hello / device info
    0x31 + 6 bytes  set the device clock
    0x35            read the device settings
    0x3b            reset the settings (keeps the stored records)
    0x35            read the settings again
    0x43 00 20 ..   set the storage/sampling interval to 1 second
    0x43 00 04 ..   turn the meter's Bluetooth back on (the reset turns it off)
    0x45 01         start recording

Usage:
    unit325f_recover.py [--port /dev/ttyUSB0] [--interval 1] [--no-reset]
                        [--no-record] [--seconds 30]
"""
import argparse
import glob
import os
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import unit325f_protocol as proto

BAUD = 115200
USB_ID = "usb-1a86_USB_Serial"


def find_port(preferred=None):
    if preferred:
        for link in glob.glob("/dev/serial/by-id/*"):
            if USB_ID in link:
                return os.path.realpath(link)
        if os.path.exists(preferred):
            return preferred
    for link in glob.glob("/dev/serial/by-id/*"):
        if USB_ID in link:
            return os.path.realpath(link)
    nodes = sorted(glob.glob("/dev/ttyUSB*"))
    return nodes[0] if nodes else None


def open_serial(port, baud=BAUD):
    import termios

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
        termios.tcsetattr(fd, termios.TCSANOW,
                          [iflag, oflag, cflag, lflag, speed, speed, cc])
        termios.tcflush(fd, termios.TCIFLUSH)
    except Exception:
        os.close(fd)
        raise
    return fd


def describe(body):
    rtype = body[0]
    if rtype == proto.RESP_DEVICE_INFO and len(body) == 0x17:
        name, major, minor = proto.decode_device_info(body)
        return "device %r firmware %d.%d" % (name, major, minor)
    if rtype == proto.RESP_RECORD_COUNT and len(body) == 5:
        return "stored records: %d" % proto.decode_record_count(body)
    if rtype == proto.RESP_MEASUREMENT and len(body) == 50:
        m = proto.decode_measurement(body)
        return ("T1..T4 = %s  status %s  aux %.3f"
                % (", ".join("%.3f" % v for v in m["ch"]),
                   " ".join("%02x" % s for s in m["status"]), m["aux"]))
    if rtype == proto.RESP_SETTING:
        return "settings: " + body[1:].hex(" ")
    if rtype == proto.RESP_CHANNEL_CONFIG:
        return "channel config: " + body[1:].hex(" ")
    if rtype == proto.RESP_STATUS:
        return "status: " + body[1:].hex(" ")
    return "payload: " + body[1:].hex(" ")


class Meter:
    def __init__(self, port):
        self.fd = open_serial(port)
        self.buf = bytearray()

    def close(self):
        try:
            os.close(self.fd)
        except OSError:
            pass

    def send(self, payload):
        os.write(self.fd, proto.build_frame(payload))

    def frames(self, seconds):
        deadline = time.time() + seconds
        while time.time() < deadline:
            try:
                chunk = os.read(self.fd, 4096)
            except BlockingIOError:
                time.sleep(0.02)
                continue
            except OSError as exc:
                print("  read error: %s" % exc, flush=True)
                return
            if not chunk:
                time.sleep(0.02)
                continue
            self.buf.extend(chunk)
            while True:
                idx = self.buf.find(proto.SYNC)
                if idx < 0:
                    self.buf.clear()
                    break
                if idx:
                    del self.buf[:idx]
                if len(self.buf) < 4:
                    break
                length = struct.unpack_from(">H", self.buf, 2)[0]
                end = 4 + length
                if len(self.buf) < end:
                    break
                frame = bytes(self.buf[:end])
                del self.buf[:end]
                if proto.checksum_ok(frame):
                    yield proto.frame_body(frame)

    def step(self, label, payload, wait=8.0):
        print("--- %s : %s" % (label, payload.hex(" ")), flush=True)
        try:
            self.send(payload)
        except OSError as exc:
            print("  write error: %s" % exc, flush=True)
            return []
        got = []
        for body in self.frames(wait):
            got.append(body)
            print("  -> type=0x%02x %s" % (body[0], describe(body)), flush=True)
        if not got:
            print("  (no answer)", flush=True)
        return got


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port")
    parser.add_argument("--interval", type=int, default=1,
                        help="sampling interval in seconds (default 1)")
    parser.add_argument("--no-reset", action="store_true",
                        help="do not send the settings reset")
    parser.add_argument("--no-record", action="store_true",
                        help="do not start the recording")
    parser.add_argument("--no-ble", action="store_true",
                        help="do not turn the meter's Bluetooth back on")
    parser.add_argument("--seconds", type=float, default=30.0,
                        help="how long to watch for live frames afterwards")
    args = parser.parse_args()

    port = find_port(args.port)
    if not port:
        sys.exit("the meter is not on USB")
    print("port %s" % port, flush=True)
    meter = Meter(port)
    try:
        now = time.localtime()
        meter.step("hello", bytes([proto.CMD_DEVICE_INFO]))
        meter.step("set clock", proto.cmd_set_rtc_payload(
            now.tm_year, now.tm_mon, now.tm_mday,
            now.tm_hour, now.tm_min, now.tm_sec))
        meter.step("read settings", bytes([proto.CMD_READ_SETTING]))
        if not args.no_reset:
            meter.step("reset settings (keeps the records)",
                       bytes([proto.CMD_RESET_SETTINGS]), wait=12.0)
            meter.step("read settings again", bytes([proto.CMD_READ_SETTING]))
        meter.step("interval = %d s" % args.interval,
                   proto.cmd_set_interval_payload(args.interval))
        if not args.no_ble:
            block = bytearray(13)
            block[2] = 1
            meter.step("bluetooth on",
                       proto.cmd_set_setting_payload(proto.SETTING_BLE, block))
        if not args.no_record:
            meter.step("start recording", proto.cmd_recording_payload(True))

        print("--- watching for live frames for %.0f s ---" % args.seconds,
              flush=True)
        count = 0
        for body in meter.frames(args.seconds):
            count += 1
            print("  type=0x%02x %s" % (body[0], describe(body)), flush=True)
        print("live frames: %d" % count, flush=True)
    finally:
        meter.close()


if __name__ == "__main__":
    main()
