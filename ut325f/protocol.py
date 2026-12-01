#!/usr/bin/env python3
"""Wire protocol of the UNI-T UT325F 4-channel thermocouple meter.

Reverse engineered from the vendor's own Windows application
(``UT325F.exe``) and verified against live captures from the hardware.

Framing (identical in both directions)
--------------------------------------
    [0:2]    aa 55                 sync
    [2:4]    uint16 big endian     number of bytes that follow this field
                                      (payload + 2 checksum bytes)
    [4:4+n]  payload               first byte is the command byte on TX
                                      and the response type on RX
    [4+n:6+n] uint16 big endian    checksum = sum(bytes[0:4+n]) & 0xffff

The checksum is a plain 16-bit additive sum of every byte preceding it,
sync bytes and length field included.

Stored records (the meter's internal recording memory)
-----------------------------------------------------
Read them with command ``0x32``:

    request   32 <start block:uint16 BE> <block count:uint16 BE>
    reply     type 0x02, one frame per block of 32 records:
                  [0:3]    02 <block index:uint16 BE>
                  [3:1027] 32 records of 32 bytes

    record    [0:2]   uint16 LE  checksum:
                                (sum(bytes[2:32]) - 0x55ab) & 0xffff
              [2:6]   thermocouple type code per channel
                                (0=K 1=J 2=T 3=E 4=R 5=S 6=N 7=B)
              [6:10]  decimal places per channel
              [10]    year - 2000
              [11]    month (1-12)
              [12]    day (1-31)
              [13]    hour (0-23)
              [14]    minute (0-59)
              [15]    second (0-59)
              [16:20] float32 LE  channel 1
              [20:24] float32 LE  channel 2
              [24:28] float32 LE  channel 3
              [28:32] float32 LE  channel 4

Ask for the number of stored records with command ``0x33``; the reply is
type ``0x05`` carrying a uint32 big endian count in payload[1:5].

Usage
-----
    unit325f_protocol.py CAPTURE.bin          decode a raw capture
    unit325f_protocol.py CAPTURE.bin --csv out.csv
"""
import binascii
import struct

SYNC = b"\xaa\x55"

# command bytes
CMD_DEVICE_INFO = 0x30
CMD_SET_RTC = 0x31
CMD_READ_RECORDS = 0x32
CMD_GET_RECORD_COUNT = 0x33
CMD_ERASE_RECORDS = 0x34        # DESTRUCTIVE: erases the stored records
CMD_READ_SETTING = 0x35
CMD_READ_INFO = 0x37
CMD_RESET_SETTINGS = 0x3B       # factory reset of the settings, keeps the records
CMD_FLASH_READ_FLOW = 0x42
CMD_SET_SETTING = 0x43         # 43 <id:uint16 BE> <13 byte block>
CMD_SET_CHANNEL = 0x44          # 44 <bitmask:uint16 BE> <8 byte block>
CMD_RECORDING = 0x45            # 45 01 = start recording, 45 00 = stop recording

#: setting ids for the 0x43 command
#: The ids are bit flags, one per byte of the value block: 0x0001 is the
#: first byte, 0x0002 the second and so on - the interval takes 0x0020 for
#: its four bytes.
SETTING_HOLD = 0x0002
SETTING_BLE = 0x0004
SETTING_AUTO_POWER_OFF = 0x0008
SETTING_INTERVAL = 0x0020       # value = seconds, uint32 BE at block[5:9]
SETTING_MEASURE_MODE = 0x0040
SETTING_UNIT = 0x0080
SETTING_DIFFERENCE_MODE = 0x0100
SETTING_MAINS = 0x0200

# response types
RESP_DEVICE_INFO = 0x00
RESP_MEASUREMENT = 0x01
RESP_RECORD_BLOCK = 0x02
RESP_PROGRESS = 0x03
RESP_FINISHED = 0x04
RESP_RECORD_COUNT = 0x05
RESP_SETTING = 0x06
RESP_CHANNEL_CONFIG = 0x07
RESP_STATUS = 0x09

#: commands that only read from the meter
READ_ONLY_COMMANDS = frozenset([CMD_DEVICE_INFO, CMD_READ_RECORDS,
                                CMD_GET_RECORD_COUNT, CMD_READ_SETTING,
                                CMD_READ_INFO])

RECORD_SIZE = 32
RECORDS_PER_BLOCK = 32
RECORD_CHECKSUM_MAGIC = 0x55AB
RECORD_TS_OFFSET = 10

#: The length field of every frame the meter sends.  The length counts the
#: payload and the two checksum bytes, so it is the size of the frame minus
#: the sync marker and the length field itself.
#:
#: A lost byte makes the buffer find a sync marker in the middle of a frame
#: and read a length that belongs to no frame at all.  The buffer uses this
#: set to throw such a length away instead of waiting for thousands of
#: bytes that will never arrive.
FRAME_LENGTHS = {
    RESP_DEVICE_INFO: 25,        # 23 byte payload
    RESP_MEASUREMENT: 52,        # 50 byte payload
    RESP_RECORD_BLOCK: 1029,     # 1 + 2 + 32 * 32 byte payload
    RESP_PROGRESS: 8,            # 6 byte payload
    RESP_FINISHED: 3,            # 1 byte payload
    RESP_RECORD_COUNT: 7,        # 5 byte payload
    RESP_SETTING: 19,           # 17 byte payload
}

#: thermocouple type codes used by the device
TC_TYPES = {0: "K", 1: "J", 2: "T", 3: "E", 4: "R", 5: "S", 6: "N", 7: "B"}

#: Per-channel status byte: a thermocouple is attached to the channel.
PROBE_ATTACHED = 0x00
#: Per-channel status byte: no thermocouple is attached to the channel.
PROBE_MISSING = 0x30

CSV_HEADER = ["index", "year", "month", "day", "hour", "minute", "second",
              "ch1", "ch2", "ch3", "ch4", "tc_types", "checksum"]


# ------------------------------------------------------------------ framing


def build_frame(payload):
    """Wrap ``payload`` (command byte first) in the meter's frame format."""
    if not payload:
        raise ValueError("payload must contain at least the command byte")
    frame = bytearray(SYNC)
    frame += struct.pack(">H", len(payload) + 2)
    frame += payload
    frame += struct.pack(">H", sum(frame) & 0xFFFF)
    return bytes(frame)


def frame_checksum(frame):
    """16-bit additive sum over every byte except the trailing checksum."""
    return sum(frame[:-2]) & 0xFFFF


def checksum_ok(frame):
    """True when the trailing checksum matches the frame body."""
    if len(frame) < 4:
        return False
    got = struct.unpack_from(">H", frame, len(frame) - 2)[0]
    return got == frame_checksum(frame)


def parse_frames(data):
    """Yield ``(offset, frame_bytes)`` for every framed message in ``data``."""
    i = 0
    n = len(data)
    while i + 4 <= n:
        if data[i] != 0xAA or data[i + 1] != 0x55:
            i += 1
            continue
        length = struct.unpack_from(">H", data, i + 2)[0]
        if length < 2:
            i += 1
            continue
        end = 4 + length
        if i + end - 4 > n:
            i += 1
            continue
        yield i, bytes(data[i:i + end])
        i += end


def frame_body(frame):
    """Payload of a frame (type/command byte first, checksum stripped)."""
    return frame[4:-2]


# ------------------------------------------------------- command payloads


def cmd_read_records_payload(start_block, block_count):
    """Payload for command 0x32 (read stored records)."""
    return (struct.pack(">B", CMD_READ_RECORDS)
            + struct.pack(">H", start_block)
            + struct.pack(">H", block_count))


def cmd_set_rtc_payload(year, month, day, hour, minute, second):
    """Payload for command 0x31 (set the device clock); year is a full year.

    The year is the offset from 2000 - the same convention the record's
    year byte uses, so 2026 becomes 26 (0x1a).  The meter keeps the byte
    it is given: the capture of 2026-11-28 carries 0x1a for the year 2026,
    and the byte 0x4a that the app wrote in 2026 came back unchanged in
    the records of 2026-12-01.
    """
    return struct.pack(">BBBBBBB", CMD_SET_RTC, year - 2000, month, day,
                       hour, minute, second)


def cmd_set_setting_payload(setting_id, block):
    """Payload for command 0x43: a setting id and a 13 byte value block."""
    if len(block) != 13:
        raise ValueError("the 0x43 value block must be 13 bytes")
    return struct.pack(">B", CMD_SET_SETTING) + struct.pack(">H", setting_id) + bytes(block)


def cmd_set_interval_payload(seconds):
    """Payload that sets the storage/sampling interval to ``seconds``."""
    seconds = max(0, min(int(seconds), 86400))
    block = bytearray(13)
    block[5:9] = seconds.to_bytes(4, "big")
    return cmd_set_setting_payload(SETTING_INTERVAL, block)


def cmd_recording_payload(start):
    """Payload for command 0x45: start (1) or stop (0) the recording."""
    return bytes([CMD_RECORDING, 1 if start else 0])


def blocks_for(count):
    """Number of 32-record blocks needed to cover ``count`` records."""
    return (count + RECORDS_PER_BLOCK - 1) // RECORDS_PER_BLOCK


# --------------------------------------------------------------- decoding


def record_checksum(record):
    """Checksum the meter stores in record bytes [0:2]."""
    return (sum(record[2:RECORD_SIZE]) - RECORD_CHECKSUM_MAGIC) & 0xFFFF


def record_checksum_ok(record):
    """True when the stored checksum matches the record body."""
    got = struct.unpack_from("<H", record, 0)[0]
    return got == record_checksum(record)


def decode_record(record, block_index=None, index_in_block=None):
    """Decode one 32-byte stored record into a dictionary."""
    if len(record) != RECORD_SIZE:
        raise ValueError("record must be %d bytes" % RECORD_SIZE)
    year, month, day, hour, minute, second = record[RECORD_TS_OFFSET:16]
    ch1, ch2, ch3, ch4 = struct.unpack_from("<4f", record, 16)
    return {
        "block": block_index,
        "index_in_block": index_in_block,
        "index": (None if block_index is None or index_in_block is None
                  else block_index * RECORDS_PER_BLOCK + index_in_block),
        "year": year + 2000,
        "month": month,
        "day": day,
        "hour": hour,
        "minute": minute,
        "second": second,
        "ch1": ch1,
        "ch2": ch2,
        "ch3": ch3,
        "ch4": ch4,
        "tc_type": [TC_TYPES.get(record[2 + i], "?") for i in range(4)],
        "tc_code": list(record[2:6]),
        "decimals": list(record[6:10]),
        "raw": binascii.hexlify(record).decode(),
        "checksum_ok": record_checksum_ok(record),
    }


def decode_record_block(payload, block_index=None):
    """Decode a type 0x02 payload into a list of record dictionaries.

    ``payload`` is the response payload, i.e. body[0] is the response type.
    The block carries its own start block index in payload[1:3].

    A block holds up to :data:`RECORDS_PER_BLOCK` records.  The last block of
    a meter whose record count is not a multiple of that holds fewer, so a
    payload that is not a whole number of records is an error but a short
    one is not: it decodes into as many records as it carries.
    """
    if not payload or payload[0] != RESP_RECORD_BLOCK:
        raise ValueError("not a record block payload")
    if block_index is None:
        block_index = struct.unpack_from(">H", payload, 1)[0]
    data = payload[3:]
    if len(data) % RECORD_SIZE:
        raise ValueError("record block payload has %d payload bytes, which is "
                         "not a whole number of %d byte records"
                         % (len(data), RECORD_SIZE))
    count = len(data) // RECORD_SIZE
    return [decode_record(data[i * RECORD_SIZE:(i + 1) * RECORD_SIZE],
                          block_index, i)
            for i in range(count)]


def decode_record_count(payload):
    """Decode a type 0x05 payload into the number of stored records."""
    if not payload or payload[0] != RESP_RECORD_COUNT:
        raise ValueError("not a record count payload")
    if len(payload) != 5:
        raise ValueError("record count payload must be 5 bytes")
    return struct.unpack_from(">I", payload, 1)[0]


def decode_device_info(payload):
    """Decode a type 0x00 payload into (name, fw_major, fw_minor)."""
    if not payload or payload[0] != RESP_DEVICE_INFO:
        raise ValueError("not a device info payload")
    if len(payload) != 0x17:
        raise ValueError("device info payload must be 23 bytes")
    name = payload[1:0x15].split(b"\x00")[0].decode("latin1")
    return name, payload[0x15], payload[0x16]


def decode_progress(payload):
    """Decode a type 0x03 payload into (max, now)."""
    if not payload or payload[0] != RESP_PROGRESS:
        raise ValueError("not a progress payload")
    if len(payload) < 5:
        raise ValueError("progress payload too short")
    return struct.unpack_from(">HH", payload, 1)


def decode_measurement(payload):
    """Decode a type 0x01 payload (the frame the meter pushes every second).

    The payload is 50 bytes:

    ==========  ======  ==================================
    offset      size    meaning
    ==========  ======  ==================================
    0           1       response type 0x01
    1           16      channel 1..4 temperatures, float32 LE
    17          4       per-channel status bytes
    21          16      the same four channel values again
    37          4       status of the repeated group
    41          4       auxiliary value, float32 LE
    45          5       reserved
    ==========  ======  ==================================

    A status byte of 0x00 marks a channel with a thermocouple attached,
    0x30 (``'0'``) marks a channel with none.
    """
    if not payload or payload[0] != RESP_MEASUREMENT:
        raise ValueError("not a measurement payload")
    if len(payload) != 50:
        raise ValueError("measurement payload must be 50 bytes")
    ch = list(struct.unpack_from("<4f", payload, 1))
    return {
        "ch": ch,
        "status": list(payload[17:21]),
        "aux": struct.unpack_from("<f", payload, 41)[0],
    }


def record_to_row(rec):
    """CSV row for one decoded record."""
    return [rec["index"] if rec["index"] is not None else "",
            rec["year"], rec["month"], rec["day"],
            rec["hour"], rec["minute"], rec["second"],
            "%.4f" % rec["ch1"], "%.4f" % rec["ch2"],
            "%.4f" % rec["ch3"], "%.4f" % rec["ch4"],
            "/".join(rec["tc_type"]),
            "ok" if rec["checksum_ok"] else "BAD"]


# ---------------------------------------------------------------- command line


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        print("usage: %s CAPTURE.bin [--csv out.csv]" % argv[0])
        return 2
    path = argv[1]
    csv_path = None
    if "--csv" in argv:
        csv_path = argv[argv.index("--csv") + 1]

    data = open(path, "rb").read()
    counts = {}
    records = []
    bad = 0
    for _, frame in parse_frames(data):
        if not checksum_ok(frame):
            bad += 1
            continue
        body = frame_body(frame)
        rtype = body[0]
        counts[rtype] = counts.get(rtype, 0) + 1
        if rtype == RESP_RECORD_BLOCK:
            for rec in decode_record_block(body):
                records.append(rec)
                if not rec["checksum_ok"]:
                    bad += 1
        elif rtype == RESP_RECORD_COUNT:
            print("stored record count: %d" % decode_record_count(body))
        elif rtype == RESP_DEVICE_INFO:
            print("device info: %r" % (decode_device_info(body),))

    print("frames by type:")
    for rtype in sorted(counts):
        print("  0x%02x  %d" % (rtype, counts[rtype]))
    print("records decoded: %d, checksum failures: %d" % (len(records), bad))
    for rec in records[:1] + records[-1:]:
        print("  %04d-%02d-%02d %02d:%02d:%02d  ch=%.3f %.3f %.3f %.3f  %s"
              % (rec["year"], rec["month"], rec["day"],
                 rec["hour"], rec["minute"], rec["second"],
                 rec["ch1"], rec["ch2"], rec["ch3"], rec["ch4"],
                 "/".join(rec["tc_type"])))

    if csv_path:
        import csv
        with open(csv_path, "w", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(CSV_HEADER)
            for rec in records:
                writer.writerow(record_to_row(rec))
        print("wrote %s" % csv_path)
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main(sys.argv))
