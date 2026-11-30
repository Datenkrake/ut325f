#!/usr/bin/env python3
"""Wake the meter up over the serial port and show what it answers.

Some UNI-T meters stop answering when their display went to sleep.  The
CH340 needs DTR (and sometimes RTS) asserted for the device side of the
UART to come alive, so this script tries the line states one by one.

Usage:
    python3 tools/spike_wake.py
"""
import os
import select
import sys
import termios
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f.link.serial_link import open_serial, resolve_port


def listen(fd, seconds, label):
    deadline = time.time() + seconds
    total = 0
    while time.time() < deadline:
        ready, _, _ = select.select([fd], [], [], 0.2)
        if not ready:
            continue
        chunk = os.read(fd, 4096)
        if not chunk:
            continue
        total += len(chunk)
        print("    %s <- %s" % (label, chunk.hex(" ")))
    return total


def set_lines(fd, dtr, rts):
    """Set the DTR and the RTS line of the port."""
    attrs = termios.tcgetattr(fd)
    iflag, oflag, cflag, lflag, ispeed, ospeed, cc = attrs
    if dtr:
        cflag |= termios.CLOCAL | termios.CREAD
    else:
        cflag &= ~termios.CLOCAL
    termios.tcsetattr(fd, termios.TCSANOW, [iflag, oflag, cflag, lflag, ispeed, ospeed, cc])


def probe(fd, label):
    """Send 0x30 and show the answer."""
    frame = proto.build_frame(bytes([proto.CMD_DEVICE_INFO]))
    os.write(fd, frame)
    total = listen(fd, 4.0, label)
    return total


def main():
    port = resolve_port("/dev/ttyUSB0")
    print("port %s" % port)
    fd = open_serial(port)

    print("\n=== the plain port ===")
    total = probe(fd, "plain")
    print("    %d bytes" % total)

    print("\n=== DTR asserted ===")
    set_lines(fd, True, True)
    total = probe(fd, "dtr")
    print("    %d bytes" % total)

    print("\n=== DTR dropped, RTS asserted ===")
    set_lines(fd, False, True)
    total = probe(fd, "rts")
    print("    %d bytes" % total)

    print("\n=== both dropped ===")
    set_lines(fd, False, False)
    total = probe(fd, "none")
    print("    %d bytes" % total)

    print("\n=== listening without sending ===")
    total = listen(fd, 15.0, "listen")
    print("    %d bytes" % total)

    os.close(fd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
