#!/usr/bin/env python3
"""Decode the real capture of a record download and check the results.

The capture was taken from the meter on 2026-11-28: a 0x32 request for block 0
followed by the meter's answer.
"""
import os
import struct
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
import unit325f_protocol as proto

CAPTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "capture_records.bin")


def main():
    data = open(CAPTURE, "rb").read()
    types = {}
    records = []
    bad_frames = 0
    for _, frame in proto.parse_frames(data):
        if not proto.checksum_ok(frame):
            bad_frames += 1
            continue
        body = proto.frame_body(frame)
        types[body[0]] = types.get(body[0], 0) + 1
        if body[0] == proto.RESP_RECORD_BLOCK:
            records.extend(proto.decode_record_block(body))

    print("frames by type:", {hex(k): v for k, v in sorted(types.items())})
    assert bad_frames == 0, "%d frames with a bad checksum" % bad_frames
    assert len(records) == 32, "expected 32 records, got %d" % len(records)
    assert all(r["checksum_ok"] for r in records), "a record checksum is wrong"

    first, last = records[0], records[-1]
    print("first: %04d-%02d-%02d %02d:%02d:%02d ch=%.3f %.3f %.3f %.3f"
          % (first["year"], first["month"], first["day"],
             first["hour"], first["minute"], first["second"],
             first["ch1"], first["ch2"], first["ch3"], first["ch4"]))
    print("last:  %04d-%02d-%02d %02d:%02d:%02d ch=%.3f %.3f %.3f %.3f"
          % (last["year"], last["month"], last["day"],
             last["hour"], last["minute"], last["second"],
             last["ch1"], last["ch2"], last["ch3"], last["ch4"]))

    # the timestamps run one second apart
    stamps = [(r["hour"], r["minute"], r["second"]) for r in records]
    seconds = [s[2] for s in stamps]
    assert seconds == list(range(seconds[0], seconds[0] + 32)), seconds

    # the request in the capture must match what the tool builds
    for _, frame in proto.parse_frames(data):
        body = proto.frame_body(frame)
        if body[0] == proto.CMD_READ_RECORDS:
            built = proto.build_frame(proto.cmd_read_records_payload(0, 1))
            print("request in capture:", frame.hex(" "))
            print("built by tool:    ", built.hex(" "))
            assert built == frame, "the built request differs from the capture"

    print("PASS")


if __name__ == "__main__":
    main()
