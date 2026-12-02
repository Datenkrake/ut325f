#!/usr/bin/env python3
"""Download the records stored in a UNI-T UT325F thermocouple meter.

The meter keeps up to 80000 record groups in its internal memory.  The
download is the one of the web app (ut325f/records.py): the record count
(0x33), then the blocks of 32 records (0x32), and every block that did not
arrive is asked for again.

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
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ut325f import protocol as proto
from ut325f.cli import open_meter
from ut325f.device import DeviceError
from ut325f.link.serial_link import DEFAULT_PORT
from ut325f.records import BLOCK_TIMEOUT, RecordDownload, write_csv, write_json


async def download(args):
    async with open_meter(args.port, verbose=args.verbose) as meter:
        try:
            info = await meter.device_info()
        except DeviceError:
            sys.exit("no answer from the meter on %s" % args.port)
        print("device %s, firmware %d.%d"
              % (info["name"], info["firmware_major"], info["firmware_minor"]))
        job = RecordDownload(meter, block_count=args.blocks or None,
                             timeout=args.timeout)
        try:
            records = await job.run()
        except DeviceError as exc:
            sys.exit(str(exc))
        print("stored records: %d (%d blocks of %d)"
              % (job.count, proto.blocks_for(job.count), proto.RECORDS_PER_BLOCK))
        if job.missing:
            print("blocks that did not arrive: %s"
                  % ", ".join(str(index) for index in job.missing))
        return records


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
                        help="seconds to wait for the next block")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="trace the frames that are sent and received")
    args = parser.parse_args()

    records = asyncio.run(download(args))
    bad = [record for record in records if not record["checksum_ok"]]
    print("read %d records, %d checksum failures" % (len(records), len(bad)))
    if args.json:
        write_json(args.output, records)
    else:
        write_csv(args.output, records)
    print("wrote %s" % args.output)


if __name__ == "__main__":
    main()
