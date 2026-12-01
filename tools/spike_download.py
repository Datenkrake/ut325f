#!/usr/bin/env python3
"""Download the stored records with the code of the app.

The app's download is the one the user clicks in the browser.  This script
runs it against the meter and reports what happened: how many blocks, how
many had to be asked for again and how long it took.

Usage:
    python3 tools/spike_download.py [blocks]
"""
import asyncio
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f.device import Device
from ut325f.link.serial_link import SerialLink, resolve_port
from ut325f.records import RecordDownload


async def main():
    blocks = int(sys.argv[1]) if len(sys.argv) > 1 else None
    port = resolve_port("/dev/ttyUSB0")
    print("port %s" % port)
    link = SerialLink(port)
    device = Device(link, timeout=30.0)
    await device.start()
    started = time.time()
    try:
        count = await device.record_count(timeout=30.0)
        print("the meter holds %d record(s) (%.1f s)"
              % (count, time.time() - started))
        if not count:
            print("there is nothing to download")
            return 1
        download = RecordDownload(device, block_count=blocks)
        records = await download.run()
        elapsed = time.time() - started
        good = sum(1 for record in records if record["checksum_ok"])
        print("downloaded %d record(s) in %.1f s" % (len(records), elapsed))
        print("  blocks: %d of %d" % (download.blocks_done, download.blocks_total))
        print("  the records with a good checksum: %d of %d" % (good, len(records)))
        if download.error:
            print("  the transfer reported: %s" % download.error)
        if records:
            first = records[0]
            last = records[-1]
            print("  the first record: %04d-%02d-%02d %02d:%02d:%02d  ch1 %.3f"
                  % (first["year"], first["month"], first["day"],
                     first["hour"], first["minute"], first["second"],
                     first["ch1"]))
            print("  the last record:  %04d-%02d-%02d %02d:%02d:%02d  ch1 %.3f"
                  % (last["year"], last["month"], last["day"],
                     last["hour"], last["minute"], last["second"], last["ch1"]))
        return 0
    finally:
        await device.stop()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
