#!/usr/bin/env python3
"""Control a UNI-T UT325F thermocouple meter over USB serial.

Everything is sent as a request frame and every answer is decoded and printed.
Read-only commands are the default; the write commands are opt-in.

    unit325f_ctl.py info          0x30  device info (name, firmware)
    unit325f_ctl.py settings      0x35  read the device settings
    unit325f_ctl.py count         0x33  number of stored records
    unit325f_ctl.py watch [sec]   live measurement frames
    unit325f_ctl.py raw <hex>     send an arbitrary payload, print the answers
    unit325f_ctl.py start         45 01  start recording
    unit325f_ctl.py stop          45 00  stop recording
    unit325f_ctl.py interval <s>  43     set the storage/sampling interval (seconds)
    unit325f_ctl.py connect                the vendor's connect sequence: 30 31 35 37
    unit325f_ctl.py ble on|off             turn the meter's Bluetooth on or off

Framing (see PROTOCOL.md):
    aa 55 | length (uint16 BE, counts payload + checksum) | payload | checksum
The checksum is the 16-bit sum of all preceding bytes.
"""
import argparse
import glob
import os
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import unit325f_protocol as proto

DEFAULT_PORT = "/dev/ttyUSB0"
BAUD = 115200
USB_ID = "usb-1a86_USB_Serial"


def resolve_port(preferred=None):
    """Find the CH340 node; the meter re-enumerates as ttyUSB0/ttyUSB1."""
    if preferred and preferred != DEFAULT_PORT:
        return preferred
    for link in glob.glob("/dev/serial/by-id/*"):
        if USB_ID in link:
            return os.path.realpath(link)
    nodes = sorted(glob.glob("/dev/ttyUSB*"))
    return nodes[0] if nodes else DEFAULT_PORT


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


class Meter:
    """Request/response client for the meter."""

    def __init__(self, port=DEFAULT_PORT, verbose=False):
        self.fd = open_serial(resolve_port(port))
        self.verbose = verbose
        self.buf = bytearray()

    def close(self):
        os.close(self.fd)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def send(self, payload):
        frame = proto.build_frame(payload)
        if self.verbose:
            print("-> %s" % frame.hex(" "))
        os.write(self.fd, frame)

    def frames(self, seconds):
        """Yield every frame that arrives within ``seconds``."""
        deadline = time.time() + seconds
        while time.time() < deadline:
            try:
                chunk = os.read(self.fd, 4096)
            except BlockingIOError:
                time.sleep(0.02)
                continue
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
                if not proto.checksum_ok(frame):
                    continue
                yield frame

    def request(self, payload, timeout=3.0, want_type=None):
        """Send a payload, return the first answer frame (or None).

        ``want_type`` skips frames of other types - the meter interleaves its
        live measurement frames with the answers, so a request for the settings
        has to pick out the type 0x06 frame specifically.
        """
        self.send(payload)
        for frame in self.frames(timeout):
            if self.verbose:
                print("<- %s" % frame[:32].hex(" "))
            if want_type is None or proto.frame_body(frame)[0] == want_type:
                return frame
        return None


# ------------------------------------------------------------------ formatting


def describe(frame):
    """Human-readable description of an answer frame."""
    body = proto.frame_body(frame)
    rtype = body[0]
    out = ["type 0x%02x (%d bytes)" % (rtype, len(body))]
    if rtype == proto.RESP_DEVICE_INFO and len(body) == 0x17:
        name, major, minor = proto.decode_device_info(body)
        out.append("device %r firmware %d.%d" % (name, major, minor))
    elif rtype == proto.RESP_RECORD_COUNT and len(body) == 5:
        out.append("stored records: %d" % proto.decode_record_count(body))
    elif rtype == proto.RESP_MEASUREMENT and len(body) == 50:
        m = proto.decode_measurement(body)
        out.append("T1..T4 = %s" % ", ".join("%.3f" % v for v in m["ch"]))
        out.append("status %s aux %.3f"
                   % (" ".join("%02x" % s for s in m["status"]), m["aux"]))
    elif rtype == proto.RESP_SETTING:
        out.append("device setting payload: " + body[1:].hex(" "))
    elif rtype == proto.RESP_CHANNEL_CONFIG:
        out.append("channel config payload: " + body[1:].hex(" "))
    elif rtype == proto.RESP_RECORD_BLOCK:
        recs = proto.decode_record_block(body)
        good = sum(1 for r in recs if r["checksum_ok"])
        out.append("record block %d: %d records, %d with a good checksum"
                   % (recs[0]["block"] if recs else -1, len(recs), good))
        if recs:
            r = recs[0]
            out.append("first: %04d-%02d-%02d %02d:%02d:%02d  ch=%.3f %.3f %.3f %.3f  %s"
                       % (r["year"], r["month"], r["day"], r["hour"], r["minute"],
                          r["second"], r["ch1"], r["ch2"], r["ch3"], r["ch4"],
                          "/".join(r["tc_type"])))
    else:
        out.append("payload: " + body[1:].hex(" "))
    return "\n  ".join(out)


# ------------------------------------------------------------------ commands


def cmd_info(args):
    with Meter(args.port, args.verbose) as m:
        frame = m.request(bytes([proto.CMD_DEVICE_INFO]), timeout=20.0,
                          want_type=proto.RESP_DEVICE_INFO)
        if frame is None:
            print("no answer")
            return
        print(describe(frame))


def cmd_settings(args):
    with Meter(args.port, args.verbose) as m:
        frame = m.request(bytes([proto.CMD_READ_SETTING]), timeout=20.0,
                          want_type=proto.RESP_SETTING)
        if frame is None:
            print("no answer")
            return
        body = proto.frame_body(frame)
        print("device settings")
        print("  hold            = %s" % (body[2] if len(body) > 2 else "?"))
        print("  bluetooth       = %s" % (body[3] if len(body) > 3 else "?"))
        print("  auto power off  = %s" % (body[4] if len(body) > 4 else "?"))
        print("  interval (s)    = %s" % (body[9] if len(body) > 9 else "?"))
        print("  measure mode    = %s" % (body[10] if len(body) > 10 else "?"))
        print("  unit            = %s" % (body[11] if len(body) > 11 else "?"))
        print("  difference mode = %s" % (body[12] if len(body) > 12 else "?"))
        print("  raw             = %s" % body[1:].hex(" "))


def cmd_count(args):
    with Meter(args.port, args.verbose) as m:
        frame = m.request(bytes([proto.CMD_GET_RECORD_COUNT]), timeout=20.0,
                          want_type=proto.RESP_RECORD_COUNT)
        if frame is None:
            print("no answer")
            return
        print(describe(frame))


def cmd_watch(args):
    with Meter(args.port, args.verbose) as m:
        print("watching %s (ctrl-c to stop)" % args.port, flush=True)
        try:
            for frame in m.frames(args.seconds or 3600):
                body = proto.frame_body(frame)
                if body[0] != proto.RESP_MEASUREMENT:
                    print(describe(frame), flush=True)
                    continue
                meas = proto.decode_measurement(body)
                ch = " ".join("T%d %8.3f" % (i + 1, v)
                              for i, v in enumerate(meas["ch"]))
                print("%s | aux %8.3f | %s"
                      % (ch, meas["aux"],
                         " ".join("%02x" % s for s in meas["status"])), flush=True)
        except KeyboardInterrupt:
            pass


def cmd_raw(args):
    payload = bytes.fromhex(args.hex.replace(" ", ""))
    with Meter(args.port, args.verbose) as m:
        m.send(payload)
        for frame in m.frames(args.seconds):
            print(describe(frame))


def cmd_start(args):
    with Meter(args.port, args.verbose) as m:
        m.send(proto.cmd_recording_payload(True))
        for frame in m.frames(args.seconds):
            print(describe(frame))


def cmd_stop(args):
    with Meter(args.port, args.verbose) as m:
        m.send(proto.cmd_recording_payload(False))
        for frame in m.frames(args.seconds):
            print(describe(frame))


def cmd_interval(args):
    with Meter(args.port, args.verbose) as m:
        m.send(proto.cmd_set_interval_payload(args.seconds_value))
        for frame in m.frames(args.seconds):
            print(describe(frame))


def cmd_ble(args):
    with Meter(args.port, args.verbose) as m:
        block = bytearray(13)
        block[2] = 1 if args.state == "on" else 0
        m.send(proto.cmd_set_setting_payload(proto.SETTING_BLE, block))
        for frame in m.frames(args.seconds):
            print(describe(frame))


def cmd_connect(args):
    """The sequence the vendor app sends when it opens the port."""
    now = time.localtime()
    with Meter(args.port, args.verbose) as m:
        for payload in (bytes([proto.CMD_DEVICE_INFO]),
                        proto.cmd_set_rtc_payload(now.tm_year, now.tm_mon, now.tm_mday,
                                                 now.tm_hour, now.tm_min, now.tm_sec),
                        bytes([proto.CMD_READ_SETTING]),
                        bytes([proto.CMD_READ_INFO])):
            m.send(payload)
            time.sleep(0.2)
        for frame in m.frames(args.seconds):
            print(describe(frame))


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("-p", "--port", default=DEFAULT_PORT)
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("info", help="device info (0x30)").set_defaults(func=cmd_info)
    sub.add_parser("settings", help="read device settings (0x35)").set_defaults(
        func=cmd_settings)
    sub.add_parser("count", help="stored record count (0x33)").set_defaults(
        func=cmd_count)

    p = sub.add_parser("watch", help="live measurement frames")
    p.add_argument("seconds", nargs="?", type=float, default=0.0)
    p.set_defaults(func=cmd_watch)

    p = sub.add_parser("raw", help="send an arbitrary payload")
    p.add_argument("hex")
    p.add_argument("--seconds", type=float, default=3.0)
    p.set_defaults(func=cmd_raw)

    p = sub.add_parser("start", help="start recording (45 01)")
    p.add_argument("--seconds", type=float, default=5.0)
    p.set_defaults(func=cmd_start)

    p = sub.add_parser("stop", help="stop recording (45 00)")
    p.add_argument("--seconds", type=float, default=5.0)
    p.set_defaults(func=cmd_stop)

    p = sub.add_parser("interval", help="set the storage/sampling interval (43)")
    p.add_argument("seconds_value", type=int)
    p.add_argument("--seconds", type=float, default=5.0)
    p.set_defaults(func=cmd_interval)

    p = sub.add_parser("connect", help="the vendor connect sequence")
    p.add_argument("--seconds", type=float, default=8.0)
    p.set_defaults(func=cmd_connect)

    p = sub.add_parser("ble", help="turn the meter's Bluetooth on or off")
    p.add_argument("state", choices=["on", "off"])
    p.add_argument("--seconds", type=float, default=5.0)
    p.set_defaults(func=cmd_ble)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
