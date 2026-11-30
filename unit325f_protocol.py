#!/usr/bin/env python3
"""The wire protocol of the UNI-T UT325F 4-channel thermocouple meter.

The code lives in :mod:`ut325f.protocol` now; this script is the thin
wrapper that keeps the old command line working:

    unit325f_protocol.py CAPTURE.bin
    unit325f_protocol.py CAPTURE.bin --csv out.csv
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ut325f.protocol import (  # noqa: F401
    CMD_DEVICE_INFO,
    CMD_ERASE_RECORDS,
    CMD_FLASH_READ_FLOW,
    CMD_GET_RECORD_COUNT,
    CMD_READ_INFO,
    CMD_READ_RECORDS,
    CMD_READ_SETTING,
    CMD_RECORDING,
    CMD_RESET_SETTINGS,
    CMD_SET_CHANNEL,
    CMD_SET_RTC,
    CMD_SET_SETTING,
    CSV_HEADER,
    PROBE_ATTACHED,
    PROBE_MISSING,
    READ_ONLY_COMMANDS,
    RECORD_CHECKSUM_MAGIC,
    RECORD_SIZE,
    RECORDS_PER_BLOCK,
    RESP_CHANNEL_CONFIG,
    RESP_DEVICE_INFO,
    RESP_FINISHED,
    RESP_MEASUREMENT,
    RESP_PROGRESS,
    RESP_RECORD_BLOCK,
    RESP_RECORD_COUNT,
    RESP_SETTING,
    RESP_STATUS,
    SETTING_BLE,
    SETTING_DIFFERENCE_MODE,
    SETTING_HOLD,
    SETTING_INTERVAL,
    SETTING_MAINS,
    SETTING_MEASURE_MODE,
    SETTING_UNIT,
    SYNC,
    TC_TYPES,
    blocks_for,
    build_frame,
    checksum_ok,
    cmd_read_records_payload,
    cmd_recording_payload,
    cmd_set_interval_payload,
    cmd_set_rtc_payload,
    cmd_set_setting_payload,
    decode_device_info,
    decode_measurement,
    decode_progress,
    decode_record,
    decode_record_block,
    decode_record_count,
    frame_body,
    frame_checksum,
    main,
    parse_frames,
    record_checksum,
    record_checksum_ok,
    record_to_row,
)

if __name__ == "__main__":
    sys.exit(main(sys.argv))
