#!/usr/bin/env python3
"""Try the meter on every baud rate and show what answers.

The meter answers 0x30 with its name and firmware.  This script sends it
on every baud rate the CH340 could be set to and reports the answers, so a
wrong baud rate can be told apart from a sleeping meter.

Usage:
    python3 tools/spike_baud.py
"""
import os
import select
import sys
import termios
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f.link.serial_link import resolve_port

BAUDS = (9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600)


def open_at(port, baud):
    fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    attrs = termios.tcgetattr(fd)
    speed = getattr(termios, "B%d" % baud)
    iflag, oflag, cflag, lflag, ispeed, ospeed, cc = attrs
    iflag &= ~(termios.IGNBRK | termios.BRKINT | termios.PARMRK
               | termios.ISTRIP | termios.INLCR | termios.IGNCR
               | termios.ICRNL | termios.IXON)
    oflag &= ~termios.OPOST
    cflag &= ~(termios.CSIZE | termios.PARENB | termios.CSTOPB)
    cflag |= termios.CS8 | termios.CREAD | termios.CLOCAL
    termios.tcsetattr(fd, termios.TCSANOW, [iflag, oflag, cflag, lflag, speed, speed, cc])
    termios.tcflush(fd, termios.TCIFLUSH)
    return fd


def main():
    port = resolve_port("/dev/ttyUSB0")
    print("port %s" % port)
    for baud in BAUDS:
        try:
            fd = open_at(port, baud)
        except Exception as exc:
            print("%7d: cannot open (%s)" % (baud, exc))
            continue
        try:
            frame = proto.build_frame(bytes([proto.CMD_DEVICE_INFO]))
            os.write(fd, frame)
            deadline = time.time() + 4.0
            got = b""
            while time.time() < deadline:
                ready, _, _ = select.select([fd], [], [], 0.2)
                if not ready:
                    continue
                chunk = os.read(fd, 4096)
                if not chunk:
                    continue
                got += chunk
            if got:
                print("%7d: %s" % (baud, got.hex(" ")))
                body = proto.frame_body(got)
                if body and body[0] == proto.RESP_DEVICE_INFO:
                    name, major, minor = proto.decode_device_info(body)
                    print("         device %r firmware %d.%d" % (name, major, minor))
            else:
                print("%7d: nothing" % baud)
        finally:
            os.close(fd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
