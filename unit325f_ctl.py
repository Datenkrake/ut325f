#!/usr/bin/env python3
"""Control a UNI-T UT325F thermocouple meter over USB serial.

Read-only commands are the default; the write commands are opt-in.

    unit325f_ctl.py info          0x30  device info (name, firmware)
    unit325f_ctl.py settings      0x35  read the device settings
    unit325f_ctl.py count         0x33  number of stored records
    unit325f_ctl.py watch [sec]   live measurements
    unit325f_ctl.py raw <hex>     send an arbitrary payload, print the answers
    unit325f_ctl.py start         45 01  start recording
    unit325f_ctl.py stop          45 00  stop recording
    unit325f_ctl.py interval <s>  43    set the storage/sampling interval (seconds)
    unit325f_ctl.py connect              the vendor's connect sequence: 30 31 35 37
    unit325f_ctl.py ble on|off           turn the meter's Bluetooth on or off

The tool drives the meter through the same device layer as the web app
(see PROTOCOL.md for the frames).
"""
import argparse
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ut325f import protocol as proto
from ut325f.cli import describe, open_meter, print_settings
from ut325f.device import DeviceTimeout
from ut325f.link.serial_link import DEFAULT_PORT

#: Every response type except the measurement frames.
ANSWER_TYPES = [rtype for rtype in range(256) if rtype != proto.RESP_MEASUREMENT]


def no_answer(exc):
    print("no answer (%s)" % exc)
    return 1


async def cmd_info(meter, args):
    info = await meter.device_info()
    print("device %r firmware %d.%d"
          % (info["name"], info["firmware_major"], info["firmware_minor"]))


async def cmd_settings(meter, args):
    print("device settings")
    print_settings(await meter.read_settings())


async def cmd_count(meter, args):
    print("stored records: %d" % await meter.record_count())


async def cmd_watch(meter, args):
    print("watching %s (ctrl-c to stop)" % args.port, flush=True)
    await asyncio.sleep(args.seconds or 3600)


def print_sample(sample):
    channels = " ".join("T%d %8.3f" % (index + 1, value)
                        for index, value in enumerate(sample.ch))
    probes = " ".join("on" if probe else "--" for probe in sample.probe)
    print("%s | aux %8.3f | %s" % (channels, sample.aux, probes), flush=True)


async def cmd_raw(meter, args):
    payload = bytes.fromhex(args.hex.replace(" ", ""))
    try:
        async for frame in meter.transfer(payload, ANSWER_TYPES,
                                          timeout=args.seconds):
            print(describe(frame.body))
    except DeviceTimeout:
        pass


async def cmd_start(meter, args):
    await meter.start_recording()
    print("the recording was started")


async def cmd_stop(meter, args):
    await meter.stop_recording()
    print("the recording was stopped")


async def write(meter, values):
    settings, problems = await meter.write_settings(values)
    for problem in problems:
        print(problem)
    if settings is not None:
        print_settings(settings)
    return 1 if problems else 0


async def cmd_interval(meter, args):
    return await write(meter, {"interval": args.seconds_value})


async def cmd_ble(meter, args):
    return await write(meter, {"bluetooth": args.state == "on"})


async def cmd_connect(meter, args):
    """The sequence the vendor app sends when it opens the port."""
    await cmd_info(meter, args)
    await meter.set_clock()
    print("the clock was set")
    await cmd_settings(meter, args)
    frame = await meter.request(bytes([proto.CMD_READ_INFO]), proto.RESP_SETTING)
    print("0x37: " + describe(frame.body))


async def main_async(args):
    on_sample = print_sample if args.func is cmd_watch else None
    async with open_meter(args.port, timeout=args.timeout, verbose=args.verbose,
                          on_sample=on_sample) as meter:
        try:
            return await args.func(meter, args) or 0
        except DeviceTimeout as exc:
            return no_answer(exc)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("-p", "--port", default=DEFAULT_PORT)
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument("--timeout", type=float, default=5.0,
                        help="how long a command waits for the answer")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("info", help="device info (0x30)").set_defaults(func=cmd_info)
    sub.add_parser("settings", help="read device settings (0x35)").set_defaults(
        func=cmd_settings)
    sub.add_parser("count", help="stored record count (0x33)").set_defaults(
        func=cmd_count)

    p = sub.add_parser("watch", help="live measurements")
    p.add_argument("seconds", nargs="?", type=float, default=0.0)
    p.set_defaults(func=cmd_watch)

    p = sub.add_parser("raw", help="send an arbitrary payload")
    p.add_argument("hex")
    p.add_argument("--seconds", type=float, default=3.0,
                   help="how long to wait for the next answer")
    p.set_defaults(func=cmd_raw)

    sub.add_parser("start", help="start recording (45 01)").set_defaults(func=cmd_start)
    sub.add_parser("stop", help="stop recording (45 00)").set_defaults(func=cmd_stop)

    p = sub.add_parser("interval", help="set the storage/sampling interval (43)")
    p.add_argument("seconds_value", type=int)
    p.set_defaults(func=cmd_interval)

    sub.add_parser("connect", help="the vendor connect sequence").set_defaults(
        func=cmd_connect)

    p = sub.add_parser("ble", help="turn the meter's Bluetooth on or off")
    p.add_argument("state", choices=["on", "off"])
    p.set_defaults(func=cmd_ble)

    args = parser.parse_args()
    try:
        return asyncio.run(main_async(args))
    except KeyboardInterrupt:
        return 0
    except ValueError as exc:  # a value the meter must not get
        sys.exit(str(exc))


if __name__ == "__main__":
    sys.exit(main())
