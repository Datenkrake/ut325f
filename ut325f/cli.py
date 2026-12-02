"""What the command line tools share: the meter on a serial port.

The tools at the root of the repository (``unit325f_ctl.py``,
``unit325f_recover.py``, ``unit325f_records.py``) drive the meter through
the same :class:`~ut325f.device.Device` the web app uses, so a fix in the
package reaches them too.  Everything here is standard library only, so the
tools keep working with a plain ``python3``.
"""

import contextlib
import sys

from . import protocol
from .device import Device
from .link.base import LinkError
from .link.serial_link import DEFAULT_PORT, SerialLink


@contextlib.asynccontextmanager
async def open_meter(port=DEFAULT_PORT, timeout=5.0, verbose=False, on_sample=None):
    """The meter on ``port``, as a started :class:`Device`.

    ``verbose`` prints every frame that is sent and received.  A port that
    cannot be opened ends the program with a message.
    """
    on_frame = None
    if verbose:
        def on_frame(raw):
            print("<- %s%s" % (raw[:32].hex(" "), " ..." if len(raw) > 32 else ""))
    link = SerialLink(port, on_frame=on_frame)
    if verbose:
        write = link.write

        async def traced(payload):
            print("-> %s" % protocol.build_frame(payload).hex(" "))
            await write(payload)
        link.write = traced
    device = Device(link, timeout=timeout, on_sample=on_sample)
    try:
        await device.start()
    except LinkError as exc:
        sys.exit(str(exc))
    try:
        yield device
    finally:
        await device.stop()


def describe(body):
    """A human readable description of an answer (a frame body)."""
    rtype = body[0]
    if rtype == protocol.RESP_DEVICE_INFO and len(body) == 0x17:
        name, major, minor = protocol.decode_device_info(body)
        return "device %r firmware %d.%d" % (name, major, minor)
    if rtype == protocol.RESP_RECORD_COUNT and len(body) == 5:
        return "stored records: %d" % protocol.decode_record_count(body)
    if rtype == protocol.RESP_MEASUREMENT and len(body) == 50:
        return describe_measurement(protocol.decode_measurement(body))
    if rtype == protocol.RESP_SETTING:
        return "settings: " + body[1:].hex(" ")
    if rtype == protocol.RESP_CHANNEL_CONFIG:
        return "channel config: " + body[1:].hex(" ")
    if rtype == protocol.RESP_RECORD_BLOCK:
        records = protocol.decode_record_block(body)
        good = sum(1 for record in records if record["checksum_ok"])
        return ("record block %d: %d records, %d with a good checksum"
                % (records[0]["block"] if records else -1, len(records), good))
    return "type 0x%02x: %s" % (rtype, body[1:].hex(" "))


def describe_measurement(measurement):
    """One line of a measurement: the four channels, the aux value, the status."""
    channels = " ".join("T%d %8.3f" % (index + 1, value)
                        for index, value in enumerate(measurement["ch"]))
    return "%s | aux %8.3f | %s" % (
        channels, measurement["aux"],
        " ".join("%02x" % status for status in measurement["status"]))


def print_settings(settings):
    """The settings, one field per line."""
    for field, value in settings.to_dict().items():
        print("  %-20s = %s" % (field, value))
    print("  %-20s = %s" % ("raw", settings.raw[1:].hex(" ")))
