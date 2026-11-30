#!/usr/bin/env python3
"""Read the settings of the meter and dump every byte of the answer.

This is the reading half of the settings map spike (T4): it shows what the
meter actually answers, byte by byte, so the offsets can be checked against
the protocol notes.

Usage:
    python3 tools/spike_settings.py read
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f.link.serial_link import open_serial, read_frames, resolve_port

PORT = resolve_port("/dev/ttyUSB0")


class Meter:
    """A blocking request/response client."""

    def __init__(self, port=PORT, verbose=False):
        self.fd = open_serial(port)
        self.verbose = verbose

    def close(self):
        os.close(self.fd)

    def send(self, payload):
        frame = proto.build_frame(payload)
        if self.verbose:
            print("-> %s" % frame.hex(" "))
        os.write(self.fd, frame)

    def frames(self, seconds):
        for frame in read_frames(self.fd, time.time() + seconds):
            if self.verbose:
                print("<- %s" % frame[:40].hex(" "))
            yield frame

    def request(self, payload, want=None, timeout=6.0):
        """Send a payload and wait for the answer of the wanted type."""
        self.send(payload)
        for frame in self.frames(timeout):
            body = proto.frame_body(frame)
            if want is None or body[0] == want:
                return body
        return None


def dump_settings(meter, label):
    """Read the settings and print every byte of the answer."""
    body = meter.request(bytes([proto.CMD_READ_SETTING]), proto.RESP_SETTING)
    if body is None:
        print("%s: no answer" % label)
        return None
    print("%s (%d bytes): %s" % (label, len(body), body.hex(" ")))
    for offset, value in enumerate(body):
        print("   payload[%2d] = 0x%02x (%3d)" % (offset, value, value))
    return body


def main(argv):
    verbose = "-v" in argv
    meter = Meter(verbose=verbose)
    try:
        print("=== the device info ===")
        info = meter.request(bytes([proto.CMD_DEVICE_INFO]), proto.RESP_DEVICE_INFO)
        if info is not None:
            name, major, minor = proto.decode_device_info(info)
            print("device %r firmware %d.%d" % (name, major, minor))

        print("\n=== the settings (the plain 0x35) ===")
        dump_settings(meter, "settings")

        print("\n=== the settings after the vendor connect sequence ===")
        now = time.localtime()
        meter.send(bytes([proto.CMD_DEVICE_INFO]))
        time.sleep(0.2)
        meter.send(proto.cmd_set_rtc_payload(now.tm_year, now.tm_mon, now.tm_mday,
                                             now.tm_hour, now.tm_min, now.tm_sec))
        time.sleep(0.2)
        meter.send(bytes([proto.CMD_READ_SETTING]))
        time.sleep(0.2)
        meter.send(bytes([proto.CMD_READ_INFO]))
        time.sleep(0.5)
        dump_settings(meter, "settings")

        print("\n=== the record count (0x33) ===")
        count = meter.request(bytes([proto.CMD_GET_RECORD_COUNT]),
                              proto.RESP_RECORD_COUNT, timeout=10.0)
        if count is None:
            print("no answer")
        else:
            print("stored records: %d" % proto.decode_record_count(count))
    finally:
        meter.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
