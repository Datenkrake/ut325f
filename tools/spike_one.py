#!/usr/bin/env python3
"""Probe one setting of the meter and put it back.

The script writes a value to one byte of the value block of a ``0x43``
write, reads the settings back with ``0x35`` and prints which byte of the
answer changed - that byte is the one the written byte belongs to.  The
setting is written back at the end.

Usage:
    python3 tools/spike_one.py <name> <block byte> <value>
    python3 tools/spike_one.py unit 10 1
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f.link.base import FrameBuffer
from ut325f.link.serial_link import open_serial, resolve_port

IDS = {
    "hold": proto.SETTING_HOLD,
    "bluetooth": proto.SETTING_BLE,
    "interval": proto.SETTING_INTERVAL,
    "unit": proto.SETTING_UNIT,
    "mains": proto.SETTING_MAINS,
    "poweroff": 0x0008,
}


def main():
    name = sys.argv[1]
    block_byte = int(sys.argv[2])
    value = int(sys.argv[3])
    setting_id = IDS[name]
    port = resolve_port("/dev/ttyUSB0")
    print("port %s  %s (id 0x%04x)  block[%d] = %d"
          % (port, name, setting_id, block_byte, value))
    fd = open_serial(port)
    buffer = FrameBuffer()
    deadline = time.time() + 120.0

    def settings():
        """The settings of the meter, or None."""
        attempt = 0
        while time.time() < deadline:
            attempt += 1
            os.write(fd, proto.build_frame(bytes([proto.CMD_READ_SETTING])))
            until = time.time() + 10.0
            while time.time() < until and time.time() < deadline:
                try:
                    chunk = os.read(fd, 4096)
                except BlockingIOError:
                    chunk = b""
                except OSError as exc:
                    print("  the port failed: %s" % exc)
                    return None
                if not chunk:
                    time.sleep(0.02)
                    continue
                for raw in buffer.feed(chunk):
                    body = proto.frame_body(raw)
                    if body[0] == proto.RESP_SETTING:
                        return bytes(body)
            print("  attempt %d: no answer" % attempt)
        return None

    try:
        before = settings()
        if before is None:
            print("the meter does not answer")
            return 1
        print("before: %s" % before.hex(" "))

        block = bytearray(13)
        block[block_byte] = value
        os.write(fd, proto.build_frame(
            proto.cmd_set_setting_payload(setting_id, bytes(block))))
        time.sleep(0.5)

        after = settings()
        if after is None:
            print("the meter stopped answering")
            return 1
        print("after:  %s" % after.hex(" "))
        changed = [index for index in range(min(len(before), len(after)))
                   if before[index] != after[index]]
        print("the changed answer bytes: %s" % changed)
        for index in changed:
            print("  answer[%2d]: 0x%02x -> 0x%02x"
                  % (index, before[index], after[index]))

        # Put it back.
        if "--keep" in sys.argv:
            print("left as it is (--keep)")
            return 0
        block = bytearray(13)
        block[block_byte] = before[block_byte + 1] if block_byte + 1 < len(before) else 0
        os.write(fd, proto.build_frame(
            proto.cmd_set_setting_payload(setting_id, bytes(block))))
        time.sleep(0.5)
        restored = settings()
        print("restored: %s" % (restored or b"").hex(" "))
    finally:
        os.close(fd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
