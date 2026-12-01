#!/usr/bin/env python3
"""Try the ways of opening the port that the vendor's app uses.

The CH340 in the meter sometimes does not pass any data at all.  This
script tries the ways of opening the port one after the other and reports
which one brings the frames:

    1. plain, the way the app does it,
    2. with DTR and RTS asserted,
    3. with a DTR pulse (low, then high) - some CH340 boards use it as a
       reset.

Usage:
    python3 tools/spike_open.py [seconds]
"""
import fcntl
import os
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f.link.base import FrameBuffer
from ut325f.link.serial_link import open_serial, resolve_port

#: The ioctls of the modem lines (Linux).
TIOCMGET = 0x5414
TIOCMSET = 0x5415
TIOCM_DTR = 0x002
TIOCM_RTS = 0x004


def listen(fd, seconds):
    """The frames of the port for a while."""
    buffer = FrameBuffer()
    deadline = time.time() + seconds
    frames = 0
    total = 0
    while time.time() < deadline:
        try:
            chunk = os.read(fd, 4096)
        except BlockingIOError:
            chunk = b""
        except OSError as exc:
            print("    the port failed: %s" % exc)
            break
        if chunk:
            total += len(chunk)
            frames += len(list(buffer.feed(chunk)))
        else:
            time.sleep(0.02)
    return frames, total


def get_modem(fd):
    """The modem lines of the port."""
    return struct.unpack("I", fcntl.ioctl(fd, TIOCMGET, b"\0\0\0\0"))[0]


def set_modem(fd, dtr, rts):
    """Set the modem lines of the port."""
    lines = get_modem(fd)
    if dtr:
        lines |= TIOCM_DTR
    else:
        lines &= ~TIOCM_DTR
    if rts:
        lines |= TIOCM_RTS
    else:
        lines &= ~TIOCM_RTS
    fcntl.ioctl(fd, TIOCMSET, struct.pack("I", lines))


def main():
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 15.0
    port = resolve_port("/dev/ttyUSB0")
    print("port %s" % port)

    modes = [
        ("plain", None),
        ("DTR and RTS high", "high"),
        ("DTR pulse", "pulse"),
    ]
    for name, mode in modes:
        print("\n--- %s" % name)
        fd = open_serial(port)
        try:
            if mode == "high":
                set_modem(fd, True, True)
            elif mode == "pulse":
                set_modem(fd, False, False)
                time.sleep(0.2)
                set_modem(fd, True, True)
            frames, total = listen(fd, seconds)
            print("  %d frame(s), %d byte(s)" % (frames, total))
            if frames:
                print("  -> this one works")
                return 0
        finally:
            os.close(fd)
    print("\nnone of them brought a single frame")
    return 1


if __name__ == "__main__":
    sys.exit(main())
