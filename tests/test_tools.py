#!/usr/bin/env python3
"""End-to-end test of the UT325F tools against a simulated meter on a pty."""
import os
import pty
import struct
import subprocess
import sys
import termios
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import unit325f_protocol as proto

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def make_record(second, value):
    body = bytearray()
    body += struct.pack("<H", 0)                       # checksum placeholder
    body += bytes([0, 0, 0, 0])                        # tc types K,K,K,K
    body += bytes([0, 0, 3, 3])                        # decimals
    body += bytes([2026 - 2000, 11, 28, 15, 45, second])
    body += struct.pack("<4f", value, value + 0.5, 19.2343, 21.1638)
    body = bytes(body)
    return struct.pack("<H", proto.record_checksum(body)) + body[2:]


RECORDS = b"".join(make_record(27 + i, 50.0 + i * 0.5) for i in range(32))


def measurement_frame(value):
    payload = (bytes([proto.RESP_MEASUREMENT])
               + struct.pack("<4f", value, 80.0835, 19.2343, 21.1638)
               + bytes([0x00, 0x30, 0x30, 0x30])
               + struct.pack("<4f", value, 80.0835, 19.2343, 21.1638)
               + bytes([0x00, 0x00, 0x00, 0x00])
               + struct.pack("<f", value + 1.5)
               + bytes(5))
    return proto.build_frame(payload)


def fake_meter(fd, stop):
    """Answer like the real meter: live frames plus the read commands."""
    buf = bytearray()
    last = 0.0
    while not stop.is_set():
        now = time.time()
        if now - last > 0.2:
            last = now
            try:
                os.write(fd, measurement_frame(21.25))
            except OSError:
                return
        try:
            chunk = os.read(fd, 4096)
        except BlockingIOError:
            time.sleep(0.01)
            continue
        if not chunk:
            time.sleep(0.01)
            continue
        buf.extend(chunk)
        while len(buf) >= 4:
            idx = buf.find(b"\xaa\x55")
            if idx < 0:
                buf.clear()
                break
            if idx:
                del buf[:idx]
            if len(buf) < 4:
                break
            length = struct.unpack_from(">H", buf, 2)[0]
            if len(buf) < 4 + length:
                break
            frame = bytes(buf[:4 + length])
            del buf[:4 + length]
            body = proto.frame_body(frame)
            cmd = body[0]
            if cmd == proto.CMD_DEVICE_INFO:
                os.write(fd, proto.build_frame(
                    bytes([proto.RESP_DEVICE_INFO]) + b"UT325F".ljust(20, b"\x00")
                    + bytes([1, 5])))
            elif cmd == proto.CMD_GET_RECORD_COUNT:
                os.write(fd, proto.build_frame(
                    bytes([proto.RESP_RECORD_COUNT])
                    + struct.pack(">I", len(RECORDS) // proto.RECORD_SIZE)))
            elif cmd == proto.CMD_READ_RECORDS:
                start, count = struct.unpack_from(">HH", body, 1)
                print("  [fake] 0x32 start=%d count=%d" % (start, count))
                for b in range(start, start + count):
                    os.write(fd, proto.build_frame(
                        bytes([proto.RESP_RECORD_BLOCK]) + struct.pack(">H", b) + RECORDS))
                os.write(fd, proto.build_frame(bytes([proto.RESP_FINISHED])))


def run():
    master, slave = pty.openpty()
    import tty
    tty.setraw(master)
    tty.setraw(slave)
    os.set_blocking(master, False)
    port = os.ttyname(slave)
    stop = threading.Event()
    thread = threading.Thread(target=fake_meter, args=(master, stop), daemon=True)
    thread.start()

    print("--- live stream ---")
    proc = subprocess.run(
        [sys.executable, os.path.join(REPO, "unit325f.py"), "--port", port,
         "--seconds", "3"],
        capture_output=True, text=True, timeout=60)
    print(proc.stdout.strip())
    if proc.stderr:
        print("stderr:", proc.stderr)
    lines = [l for l in proc.stdout.strip().splitlines() if l.startswith("T1")]
    assert len(lines) >= 5, "expected several live lines, got %d" % len(lines)
    assert "T1   21.250" in lines[0], lines[0]

    print("\n--- record download ---")
    out = "/tmp/kilo/test_records.csv"
    proc = subprocess.run(
        [sys.executable, os.path.join(REPO, "unit325f_records.py"),
         "--port", port, "-o", out],
        capture_output=True, text=True, timeout=60)
    print(proc.stdout.strip())
    if proc.stderr:
        print("stderr:", proc.stderr)
    assert proc.returncode == 0, "downloader failed"

    csv_lines = open(out).read().splitlines()
    assert csv_lines[0].startswith("index,year,month"), csv_lines[0]
    assert len(csv_lines) == 33, "expected 32 records, got %d" % (len(csv_lines) - 1)
    assert csv_lines[1].split(",")[1] == "2026", csv_lines[1]
    assert csv_lines[1].split(",")[-1] == "ok", csv_lines[1]
    print("CSV:")
    for line in csv_lines[:3]:
        print("  " + line)
    stop.set()
    print("PASS")


if __name__ == "__main__":
    run()
