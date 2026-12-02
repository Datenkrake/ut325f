#!/usr/bin/env python3
"""Bring the UT325F back into the known state and make it measure every second.

The meter can end up in a state where it shows a clock badge and a
difference mode instead of live readings.  The vendor's own app recovers
from that with the factory reset of the settings - which **erases the
stored records** (it did on 2026-12-01).  Download them first.

The sequence is the one of the web app's "Reset to the known state" button
(ut325f/recovery.py):

    0x30            device info
    0x31 + 6 bytes  set the device clock
    0x35            read the device settings
    0x3b            reset the settings (erases the stored records)
    0x35            read the settings again
    0x43 ..         the interval, the auto power off off, the Bluetooth on
    0x35            read the settings back
    0x45 01         start recording

Usage:
    unit325f_recover.py [--port /dev/ttyUSB0] [--interval 1] [--no-reset]
                        [--no-record] [--no-ble] [--seconds 30]
"""
import argparse
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ut325f import recovery
from ut325f.cli import open_meter, print_settings
from ut325f.link.serial_link import DEFAULT_PORT


async def without_reset(meter, args):
    """The writes of the known state, without the factory reset."""
    values = {"interval": args.interval, "auto_power_off": False}
    if not args.no_ble:
        values["bluetooth"] = True
    settings, problems = await meter.write_settings(values)
    if not args.no_record:
        await meter.start_recording()
    for problem in problems:
        print("  " + problem)
    if settings is not None:
        print("settings now:")
        print_settings(settings)
    return 1 if problems else 0


async def with_reset(meter, args):
    try:
        result = await recovery.reset_to_known_state(
            meter, interval=args.interval, bluetooth=not args.no_ble,
            record=not args.no_record)
    except recovery.RecoveryError as exc:
        print("the meter is not in the known state: %s" % exc)
        return 1
    for step in result.steps:
        print("  %s" % step)
    for error in result.errors:
        print("  ! %s" % error)
    if result.final is not None:
        print("settings now:")
        print_settings(result.final)
    return 0


async def main_async(args):
    count = {"samples": 0}

    def on_sample(_sample):
        count["samples"] += 1

    async with open_meter(args.port, on_sample=on_sample) as meter:
        print("port %s" % meter.link.path, flush=True)
        status = await (without_reset if args.no_reset else with_reset)(meter, args)
        print("--- watching for live frames for %.0f s ---" % args.seconds, flush=True)
        count["samples"] = 0
        await asyncio.sleep(args.seconds)
        print("live frames: %d" % count["samples"], flush=True)
    return status


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", default=DEFAULT_PORT)
    parser.add_argument("--interval", type=int, default=1,
                        help="sampling interval in seconds (default 1)")
    parser.add_argument("--no-reset", action="store_true",
                        help="do not send the factory reset, only the writes")
    parser.add_argument("--no-record", action="store_true",
                        help="do not start the recording")
    parser.add_argument("--no-ble", action="store_true",
                        help="do not turn the meter's Bluetooth back on")
    parser.add_argument("--seconds", type=float, default=30.0,
                        help="how long to watch for live frames afterwards")
    args = parser.parse_args()
    try:
        return asyncio.run(main_async(args))
    except ValueError as exc:  # a value the meter must not get
        sys.exit(str(exc))


if __name__ == "__main__":
    sys.exit(main())
