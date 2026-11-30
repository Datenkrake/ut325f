#!/usr/bin/env python3
"""Download the records stored in a UNI-T UT325F thermocouple meter.

The meter keeps up to 80000 record groups in its internal memory.  The
Windows app asks for them with command 0x32:

    request   32 <start block:uint16 BE> <block count:uint16 BE>
    reply     type 0x02, one frame per block of 32 records:
                  [0:3]    02 <block index:uint16 BE>
                  [3:1027] 32 records of 32 bytes

Only read-only commands are sent (0x30 device info, 0x33 record count,
0x32 read records).

Usage:
    unit325f_records.py                       download to records.csv
    unit325f_records.py -o out.csv            choose the output file
    unit325f_records.py --json                write JSON instead of CSV
    unit325f_records.py --blocks 10           only read the first 10 blocks
    unit325f_records.py --port /dev/ttyUSB1   use another port
"""
import argparse
import csv
import json
import os
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import unit325f_protocol as proto

DEFAULT_PORT = "/dev/ttyUSB0"
BAUD = 115200

BLOCK_TIMEOUT = 20.0


# --------------------------------------------------------------- serial port


def open_serial(port, baud=BAUD):
    """Open a serial port with stdlib termios (no pyserial needed)."""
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
        attrs = [iflag, oflag, cflag, lflag, speed, speed, cc]
        termios.tcsetattr(fd, termios.TCSANOW, attrs)
        termios.tcflush(fd, termios.TCIFLUSH)
    except Exception:
        os.close(fd)
        raise
    return fd


class Meter:
    """Minimal request/response client for the meter."""

    def __init__(self, fd, verbose=False):
        self.fd = fd
        self.verbose = verbose
        self.buf = bytearray()

    # -- low level ---------------------------------------------------------

    def send(self, payload):
        frame = proto.build_frame(payload)
        if self.verbose:
            print("-> %s" % frame.hex())
        os.write(self.fd, frame)
        return frame

    def read_frames(self, deadline):
        """Yield frames until ``deadline`` (absolute time) is reached."""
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
                if self.verbose:
                    print("<- %s" % frame[:24].hex()
                          + ("..." if len(frame) > 24 else ""))
                yield frame

    # -- commands ----------------------------------------------------------

    def request(self, payload, want, timeout=5.0):
        """Send ``payload`` and return the first frame with type ``want``."""
        self.send(payload)
        deadline = time.time() + timeout
        for frame in self.read_frames(deadline):
            body = proto.frame_body(frame)
            if body[0] == want:
                return body
        return None

    def device_info(self):
        body = self.request(bytes([proto.CMD_DEVICE_INFO]),
                            proto.RESP_DEVICE_INFO)
        if body is None:
            return None
        return proto.decode_device_info(body)

    def record_count(self):
        body = self.request(bytes([proto.CMD_GET_RECORD_COUNT]),
                            proto.RESP_RECORD_COUNT)
        if body is None:
            return None
        return proto.decode_record_count(body)

    def read_blocks(self, start_block, block_count, timeout=BLOCK_TIMEOUT):
        """Read ``block_count`` blocks starting at ``start_block``.

        Returns the list of decoded records.  The meter answers with one
        type 0x02 frame per block; it also emits progress (0x03) and a
        finished (0x04) marker.
        """
        self.send(proto.cmd_read_records_payload(start_block, block_count))
        records = []
        deadline = time.time() + timeout
        for frame in self.read_frames(deadline):
            body = proto.frame_body(frame)
            rtype = body[0]
            if rtype == proto.RESP_RECORD_BLOCK:
                records.extend(proto.decode_record_block(body))
                if len(records) >= block_count * proto.RECORDS_PER_BLOCK:
                    break
            elif rtype == proto.RESP_FINISHED:
                break
        return records


# --------------------------------------------------------------------- main


def write_csv(path, records):
    with open(path, "w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(proto.CSV_HEADER)
        for rec in records:
            writer.writerow(proto.record_to_row(rec))


def write_json(path, records):
    out = []
    for rec in records:
        item = dict(rec)
        item.pop("raw", None)
        out.append(item)
    with open(path, "w") as fh:
        json.dump(out, fh, indent=1)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("-p", "--port", default=DEFAULT_PORT, help="serial port")
    parser.add_argument("-o", "--output", default="records.csv",
                        help="output file (records.csv)")
    parser.add_argument("--json", action="store_true",
                        help="write JSON instead of CSV")
    parser.add_argument("--blocks", type=int, default=0,
                        help="only read this many blocks (default: all)")
    parser.add_argument("--timeout", type=float, default=BLOCK_TIMEOUT,
                        help="seconds to wait for the transfer")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="trace the frames that are sent and received")
    args = parser.parse_args()

    try:
        fd = open_serial(args.port)
    except OSError as exc:
        sys.exit("cannot open %s: %s" % (args.port, exc))

    try:
        meter = Meter(fd, verbose=args.verbose)
        info = meter.device_info()
        if info is None:
            sys.exit("no answer from the meter on %s" % args.port)
        name, fw_major, fw_minor = info
        print("device %s, firmware %d.%d" % (name, fw_major, fw_minor))

        count = meter.record_count()
        if count is None:
            sys.exit("the meter did not report its record count")
        blocks = proto.blocks_for(count)
        print("stored records: %d (%d blocks of %d)"
              % (count, blocks, proto.RECORDS_PER_BLOCK))

        if args.blocks:
            blocks = min(blocks, args.blocks)

        records = []
        for first in range(0, blocks, 8):
            last = min(first + 8, blocks)
            print("reading blocks %d..%d" % (first, last - 1))
            records.extend(meter.read_blocks(first, last - first,
                                             timeout=args.timeout))
    finally:
        os.close(fd)

    bad = [rec for rec in records if not rec["checksum_ok"]]
    print("read %d records, %d checksum failures" % (len(records), len(bad)))

    if args.json:
        write_json(args.output, records)
    else:
        write_csv(args.output, records)
    print("wrote %s" % args.output)


if __name__ == "__main__":
    main()
