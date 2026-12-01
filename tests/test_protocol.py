"""The protocol layer: the framing, the checksums and the decoders."""

import struct

import pytest

from ut325f import protocol as proto


def test_build_frame_matches_the_capture():
    """The frame of the 0x32 request is byte-identical to the capture."""
    frame = proto.build_frame(proto.cmd_read_records_payload(0, 1))
    assert frame == bytes.fromhex("aa55000732000000010139")


def test_checksum_is_the_sum_of_the_preceding_bytes():
    frame = proto.build_frame(bytes([proto.CMD_DEVICE_INFO]))
    assert proto.checksum_ok(frame)
    assert proto.frame_checksum(frame) == struct.unpack(">H", frame[-2:])[0]


def test_a_broken_checksum_is_detected():
    frame = bytearray(proto.build_frame(bytes([proto.CMD_DEVICE_INFO])))
    frame[-1] ^= 0xFF
    assert not proto.checksum_ok(frame)


def test_parse_frames_skips_the_garbage():
    data = b"\x00\x11\x22" + proto.build_frame(bytes([proto.CMD_DEVICE_INFO]))
    frames = [frame for _, frame in proto.parse_frames(data)]
    assert len(frames) == 1
    assert proto.checksum_ok(frames[0])


def test_parse_frames_yields_the_offset():
    data = b"xx" + proto.build_frame(bytes([proto.CMD_DEVICE_INFO]))
    offsets = [offset for offset, _ in proto.parse_frames(data)]
    assert offsets == [2]


def test_decode_device_info():
    payload = (bytes([proto.RESP_DEVICE_INFO]) + b"UT325F".ljust(20, b"\x00")
               + bytes([1, 5]))
    name, major, minor = proto.decode_device_info(payload)
    assert name == "UT325F"
    assert (major, minor) == (1, 5)


def test_decode_device_info_rejects_the_wrong_type():
    with pytest.raises(ValueError):
        proto.decode_device_info(bytes([0x01]) + bytes(22))


def test_decode_measurement():
    payload = (bytes([proto.RESP_MEASUREMENT])
               + struct.pack("<4f", 21.25, 80.08, 19.23, 21.16)
               + bytes([0x00, 0x30, 0x30, 0x30])
               + struct.pack("<4f", 21.25, 80.08, 19.23, 21.16)
               + bytes(4)
               + struct.pack("<f", 22.75)
               + bytes(5))
    decoded = proto.decode_measurement(payload)
    assert decoded["ch"] == pytest.approx([21.25, 80.08, 19.23, 21.16])
    assert decoded["status"] == [0x00, 0x30, 0x30, 0x30]
    assert decoded["aux"] == pytest.approx(22.75)


def test_decode_measurement_needs_50_bytes():
    with pytest.raises(ValueError):
        proto.decode_measurement(bytes([proto.RESP_MEASUREMENT]) + bytes(10))


def test_decode_record_count():
    payload = bytes([proto.RESP_RECORD_COUNT]) + struct.pack(">I", 4439)
    assert proto.decode_record_count(payload) == 4439


def test_decode_progress():
    payload = bytes([proto.RESP_PROGRESS]) + struct.pack(">HH", 100, 7)
    assert proto.decode_progress(payload) == (100, 7)


def test_decode_record_block():
    record = bytearray(32)
    record[10:16] = bytes([26, 11, 28, 15, 45, 27])
    struct.pack_into("<4f", record, 16, 1.0, 2.0, 3.0, 4.0)
    checksum = proto.record_checksum(bytes(record))
    block = struct.pack("<H", checksum) + bytes(record[2:])
    payload = (bytes([proto.RESP_RECORD_BLOCK]) + struct.pack(">H", 3)
               + block * proto.RECORDS_PER_BLOCK)
    records = proto.decode_record_block(payload)
    assert len(records) == proto.RECORDS_PER_BLOCK
    assert records[0]["block"] == 3
    assert records[0]["index"] == 3 * proto.RECORDS_PER_BLOCK
    assert records[0]["year"] == 2026
    assert records[0]["ch1"] == pytest.approx(1.0)
    assert all(r["checksum_ok"] for r in records)


def test_decode_record_block_needs_a_full_block():
    with pytest.raises(ValueError):
        proto.decode_record_block(bytes([proto.RESP_RECORD_BLOCK]) + bytes(10))


def test_decode_record_block_accepts_a_partial_last_block():
    """The last block of a meter with fewer than 32 records is shorter."""
    record = bytearray(32)
    record[10:16] = bytes([26, 11, 28, 15, 45, 27])
    struct.pack_into("<4f", record, 16, 1.0, 2.0, 3.0, 4.0)
    checksum = proto.record_checksum(bytes(record))
    block = struct.pack("<H", checksum) + bytes(record[2:])
    # 28 records: the last block of a meter that holds 60.
    payload = (bytes([proto.RESP_RECORD_BLOCK]) + struct.pack(">H", 1)
               + block * 28)
    records = proto.decode_record_block(payload)
    assert len(records) == 28
    assert records[0]["block"] == 1
    assert records[0]["index"] == proto.RECORDS_PER_BLOCK
    assert all(r["checksum_ok"] for r in records)


def test_decode_record_block_needs_whole_records():
    """A payload that is not a whole number of records is an error."""
    record = bytearray(32)
    checksum = proto.record_checksum(bytes(record))
    block = struct.pack("<H", checksum) + bytes(record[2:])
    payload = (bytes([proto.RESP_RECORD_BLOCK]) + struct.pack(">H", 0)
               + block + bytes(5))
    with pytest.raises(ValueError):
        proto.decode_record_block(payload)


def test_record_checksum_detects_a_broken_record():
    record = bytearray(32)
    record[10:16] = bytes([26, 11, 28, 15, 45, 27])
    good = struct.pack("<H", proto.record_checksum(bytes(record))) + bytes(record[2:])
    assert proto.record_checksum_ok(good)
    broken = bytearray(good)
    broken[20] ^= 0xFF
    assert not proto.record_checksum_ok(bytes(broken))


def test_blocks_for():
    assert proto.blocks_for(0) == 0
    assert proto.blocks_for(1) == 1
    assert proto.blocks_for(32) == 1
    assert proto.blocks_for(33) == 2
    assert proto.blocks_for(4439) == 139


def test_cmd_set_interval_payload():
    payload = proto.cmd_set_interval_payload(1)
    assert payload[0] == proto.CMD_SET_SETTING
    assert struct.unpack_from(">H", payload, 1)[0] == proto.SETTING_INTERVAL
    assert struct.unpack_from(">I", payload, 3 + 5)[0] == 1


def test_cmd_set_rtc_payload():
    # The year is encoded as (year - 2000), the same convention the record's
    # year byte uses; the meter keeps the byte it is given.
    payload = proto.cmd_set_rtc_payload(2026, 11, 28, 15, 45, 27)
    assert payload == bytes([proto.CMD_SET_RTC, 0x1A, 11, 28, 15, 45, 27])


def test_the_clock_and_the_record_use_the_same_year_byte():
    """The year byte of the set-clock command is the record's year byte."""
    payload = proto.cmd_set_rtc_payload(2026, 11, 28, 15, 45, 27)
    record = bytearray(32)
    record[10:16] = payload[1:]
    assert proto.decode_record(bytes(record))["year"] == 2026


def test_cmd_recording_payload():
    assert proto.cmd_recording_payload(True) == bytes([proto.CMD_RECORDING, 1])
    assert proto.cmd_recording_payload(False) == bytes([proto.CMD_RECORDING, 0])


def test_cmd_set_setting_payload_needs_13_bytes():
    with pytest.raises(ValueError):
        proto.cmd_set_setting_payload(proto.SETTING_HOLD, bytes(12))
