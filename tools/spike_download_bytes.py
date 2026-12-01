#!/usr/bin/env python3
"""Talk to the meter at the byte level and dump everything that comes back.

This is the spike that decides whether the meter ignores the download command
(0x32) or answers it and the USB link destroys the answer:

- nothing comes back after the request -> the meter ignores the command,
- a blob of ~1033 bytes per block comes back with a broken checksum -> the
  link loses the bytes of the burst.

The script writes **every raw chunk** with a timestamp into a capture file and
parses it leniently: every candidate frame is reported with its length field
and its checksum verdict - not only the good ones.

Usage:
    python3 tools/spike_download_bytes.py                       # one block
    python3 tools/spike_download_bytes.py --blocks 2
    python3 tools/spike_download_bytes.py --repeat 5 --pause 2
    python3 tools/spike_download_bytes.py --blocks 1 --listen 20
    python3 tools/spike_download_bytes.py --raw                # send it raw
"""
import argparse
import os
import select
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f.link.serial_link import open_serial, resolve_port

#: The frame types the meter sends, with the length of their payload.
#: A length that is not in this table is a sign of a lost byte.
KNOWN_LENGTHS = {
    0x00: 23,     # device info
    0x01: 50,     # measurement
    0x02: 1027,   # record block
    0x03: 5,      # progress
    0x04: 1,      # finished
    0x05: 5,      # record count
    0x06: 17,     # settings
    0x07: 11,     # channel config
    0x09: 1,      # status
}


def describe(frame):
    """A short description of a frame."""
    body = proto.frame_body(frame)
    if not body:
        return "empty"
    rtype = body[0]
    known = KNOWN_LENGTHS.get(rtype)
    text = "type 0x%02x" % rtype
    if known is not None and known != len(body):
        text += " (expected %d payload bytes)" % known
    if rtype == proto.RESP_RECORD_BLOCK and len(body) >= 3:
        text += " block %d" % struct.unpack_from(">H", body, 1)[0]
    if rtype == proto.RESP_RECORD_COUNT and len(body) >= 5:
        text += " count %d" % struct.unpack_from(">I", body, 1)[0]
    if rtype == proto.RESP_PROGRESS and len(body) >= 5:
        maximum, current = struct.unpack_from(">HH", body, 1)
        text += " %d/%d" % (current, maximum)
    return text


class Scanner:
    """Lenient frame scanner over a byte stream.

    Every sync marker is a candidate.  The length behind it is reported even
    when it makes no sense, because a lost byte shows up as a length that no
    frame type has.
    """

    def __init__(self, report):
        self._buffer = bytearray()
        self._report = report
        #: The bytes that were not looked at yet.
        self._scan = 0

    def feed(self, chunk):
        """Add bytes and report the candidates that are complete."""
        self._buffer.extend(chunk)
        while True:
            index = self._buffer.find(proto.SYNC, self._scan)
            if index < 0:
                # Nothing to look at: keep the last byte, it may be the start
                # of a sync marker.
                self._scan = max(0, len(self._buffer) - 1)
                return
            if len(self._buffer) - index < 4:
                self._scan = index
                return
            length = struct.unpack_from(">H", self._buffer, index + 2)[0]
            end = index + 4 + length
            if end > len(self._buffer):
                # The frame is not complete yet - wait for more bytes.
                self._scan = index
                return
            frame = bytes(self._buffer[index:end])
            ok = proto.checksum_ok(frame)
            self._report(index, length, frame, ok)
            self._scan = index + 1


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", default=None, help="serial port")
    parser.add_argument("--blocks", type=int, default=1,
                        help="how many blocks to ask for in one command")
    parser.add_argument("--repeat", type=int, default=1,
                        help="how many times the command is sent")
    parser.add_argument("--pause", type=float, default=2.0,
                        help="seconds between two requests")
    parser.add_argument("--listen", type=float, default=10.0,
                        help="seconds to listen after the last request")
    parser.add_argument("--out", default=None,
                        help="the capture file (default: a timestamped name)")
    parser.add_argument("--raw", action="store_true",
                        help="send the payload without the framing")
    args = parser.parse_args(argv)

    port = args.port or resolve_port("/dev/ttyUSB0")
    if args.out is None:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        args.out = "spike-download-%s.bin" % stamp

    payload = proto.cmd_read_records_payload(0, args.blocks)
    print("port %s" % port)
    print("payload %s" % payload.hex(" "))
    print("capture %s" % args.out)

    stats = {"ok": 0, "bad": 0, "bytes": 0}

    def report(offset, length, frame, ok):
        stats["ok" if ok else "bad"] += 1
        if ok:
            print("      frame at %d, length %d, checksum ok: %s"
                  % (offset, length, describe(frame)))
        else:
            print("      frame at %d, length %d, checksum BAD: %s"
                  % (offset, length, frame[:16].hex(" ")))

    fd = open_serial(port)
    capture = open(args.out, "wb")
    scanner = Scanner(report)
    started = time.time()
    try:
        for attempt in range(args.repeat):
            out = payload if args.raw else proto.build_frame(payload)
            print("\n--- request %d/%d: %s" % (attempt + 1, args.repeat,
                                              out.hex(" ")))
            os.write(fd, out)
            deadline = time.time() + args.listen
            while time.time() < deadline:
                ready, _, _ = select.select([fd], [], [], 0.2)
                if not ready:
                    continue
                chunk = os.read(fd, 4096)
                if not chunk:
                    continue
                stats["bytes"] += len(chunk)
                stamp = time.time() - started
                capture.write(chunk)
                capture.flush()
                print("  +%6.3f s  %4d bytes  %s"
                      % (stamp, len(chunk), chunk[:32].hex(" ")
                         + ("..." if len(chunk) > 32 else "")))
                scanner.feed(chunk)
            if attempt + 1 < args.repeat:
                time.sleep(args.pause)
    finally:
        capture.close()
        os.close(fd)

    print("\n%d bytes in %.1f s, %d frame(s) with a good checksum, %d bad"
          % (stats["bytes"], time.time() - started, stats["ok"], stats["bad"]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
