#!/usr/bin/env python3
"""Compare the readers: how much of the answer does each one get?

The meter answers the download command with a record block frame of 1033
bytes.  The CH340 hands the data over in bursts and drops bytes when the
reader is too slow, so the answer can arrive mangled.

This script sends the same request with different readers and reports how
many bytes of the record block frame arrived with a good checksum:

* ``select`` + ``os.read`` in the main thread (the way the spikes read),
* a reader thread with a blocking read (the way the app reads),
* ``cat``, which reads the port on its own.

Usage:
    python3 tools/spike_reader_compare.py [rounds]
"""
import os
import select
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f.link.serial_link import open_serial, resolve_port


def record_blocks(data):
    """The record block frames of a stream."""
    found = []
    for offset, frame in proto.parse_frames(data):
        body = proto.frame_body(frame)
        if body[0] == proto.RESP_RECORD_BLOCK:
            found.append((offset, len(frame), proto.checksum_ok(frame)))
    return found


def read_select(fd, payload, seconds):
    """The way the spikes read: select, then read what is there."""
    os.write(fd, proto.build_frame(payload))
    buffer = bytearray()
    deadline = time.time() + seconds
    while time.time() < deadline:
        ready, _, _ = select.select([fd], [], [], 0.05)
        if not ready:
            continue
        while True:
            try:
                chunk = os.read(fd, 65536)
            except BlockingIOError:
                break
            if not chunk:
                break
            buffer.extend(chunk)
    return bytes(buffer)


def read_thread(fd, payload, seconds):
    """The way the app reads: a thread with a blocking read."""
    chunks = []

    def worker():
        while not stop.is_set():
            try:
                chunk = os.read(fd, 4096)
            except BlockingIOError:
                time.sleep(0.005)
                continue
            except OSError:
                return
            if chunk:
                chunks.append(chunk)

    stop = threading.Event()
    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    time.sleep(0.2)
    os.write(fd, proto.build_frame(payload))
    time.sleep(seconds)
    stop.set()
    thread.join(1.0)
    return b"".join(chunks)


def read_cat(port, payload, seconds):
    """``cat`` reads the port on its own."""
    subprocess.run(["stty", "-F", port, "raw", "-echo"], check=False)
    cat = subprocess.Popen(["cat", port], stdout=subprocess.PIPE, bufsize=0)
    time.sleep(0.3)
    fd = open_serial(port)
    try:
        os.write(fd, proto.build_frame(payload))
        time.sleep(seconds)
    finally:
        os.close(fd)
    cat.terminate()
    data = cat.stdout.read()
    cat.wait()
    return data


def main(argv):
    rounds = int(argv[0]) if argv else 3

    port = resolve_port("/dev/ttyUSB0")
    print("port %s, %d round(s)" % (port, rounds))
    payload = proto.cmd_read_records_payload(0, 1)

    for round_index in range(rounds):
        for label, reader in (("select+read", read_select),
                              ("thread", read_thread)):
            fd = open_serial(port)
            try:
                data = reader(fd, payload, 6.0)
            finally:
                os.close(fd)
            blocks = record_blocks(data)
            print("round %d  %-12s %5d byte(s), block frames: %s"
                  % (round_index + 1, label, len(data), blocks), flush=True)

        data = read_cat(port, payload, 6.0)
        blocks = record_blocks(data)
        print("round %d  %-12s %5d byte(s), block frames: %s"
              % (round_index + 1, "cat", len(data), blocks), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
