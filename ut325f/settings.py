"""The meter's settings: decoding the answer of 0x35 and encoding a 0x43 write.

Two layouts are involved and they are *not* the same.

The **settings payload** (the answer of ``0x35``, response type ``0x06``,
17 bytes) is a flat list of fields::

    offset  meaning
    1       unused
    2       HOLD on/off
    3       Bluetooth on/off
    4       auto power off on/off
    5       unused
    6..9    storage interval in seconds, uint32 big endian
    10      measure mode
    11      temperature unit
    12      difference mode
    13      mains frequency
    14..16  unused

The **value block** of a ``0x43`` write is 13 bytes and holds the same
fields, shifted by one byte::

    block   meaning
    1       HOLD on/off
    2       Bluetooth on/off
    3       auto power off on/off
    4       unused
    5..8    storage interval in seconds, uint32 big endian
    9       measure mode
    10      temperature unit
    11      difference mode
    12      mains frequency

A field's read offset is its write offset plus one, and the interval is a
uint32 in both.  The setting id selects *which* field a write addresses; the
block carries the value.

The setting ids are **bit flags, one per byte of the value block**: the
first byte is 0x0001, the second 0x0002 (HOLD), the third 0x0004
(Bluetooth), the fourth 0x0008 (the auto power off), the fifth 0x0010 and
the interval takes 0x0020 for its four bytes.  Every id that was confirmed
against the hardware fits that pattern.

The hardware has the interval of the answer in the byte 9 - the bytes 6..8
are zero - so the uint32 that is read there gives the same number as the
single byte would.  The uint32 is read because it is the reading that also
holds for an interval of more than 255 seconds.

Only the settings with a confirmed id are writable.  The measure mode and
the difference mode have no confirmed id - they are read only.
"""

import struct

from . import protocol

#: The fields of the settings, in the order of the payload.
FIELDS = ("hold", "bluetooth", "auto_power_off", "interval",
          "measure_mode", "unit", "difference_mode", "mains_frequency")

#: The offset of every field in the settings payload (the answer of 0x35).
#: The interval is a uint32, so its offset is the first of the four bytes.
PAYLOAD_OFFSETS = {
    "hold": 2,
    "bluetooth": 3,
    "auto_power_off": 4,
    "interval": 6,
    "measure_mode": 10,
    "unit": 11,
    "difference_mode": 12,
    "mains_frequency": 13,
}

#: The offset of every field in the 13-byte value block of a 0x43 write.
BLOCK_OFFSETS = {
    "hold": 1,
    "bluetooth": 2,
    "auto_power_off": 3,
    "interval": 5,
    "measure_mode": 9,
    "unit": 10,
    "difference_mode": 11,
    "mains_frequency": 12,
}

#: The interval is a uint32, every other field is a single byte.
FIELD_WIDTHS = {"interval": 4}

#: The setting ids of the 0x43 command.
SETTING_IDS = {
    "hold": protocol.SETTING_HOLD,
    "bluetooth": protocol.SETTING_BLE,
    "auto_power_off": protocol.SETTING_AUTO_POWER_OFF,
    "interval": protocol.SETTING_INTERVAL,
    "unit": protocol.SETTING_UNIT,
    "mains_frequency": protocol.SETTING_MAINS,
}

#: The measure mode and the difference mode have no confirmed id, so they
#: cannot be written - the factory reset is the only way to change them.
READ_ONLY_FIELDS = ("measure_mode", "difference_mode")

#: The temperature units of the meter.
UNITS = {0: "C", 1: "F", 2: "K"}

#: The fields the UI can write.
#:
#: The flags are written as 0 or 1, the interval as a number of seconds and
#: the unit as its code - the value of :data:`UNITS`.
WRITABLE_FIELDS = ("hold", "bluetooth", "auto_power_off", "interval", "unit")

#: The fields that are written as a flag.
FLAG_FIELDS = ("hold", "bluetooth", "auto_power_off")

#: The measure modes of the meter.
MEASURE_MODES = {0: "max", 1: "min", 2: "normal", 3: "avg"}

#: The difference modes of the meter.
DIFFERENCE_MODES = {0: "normal", 1: "T1", 2: "T2", 3: "T3", 4: "T4"}

#: The mains frequencies of the meter.
MAINS_FREQUENCIES = {0: "50 Hz", 1: "60 Hz"}


def unit_name(code):
    """The name of a temperature unit code."""
    return UNITS.get(code, "?")


def unit_code(name):
    """The code of a temperature unit name ("C", "F" or "K")."""
    for code, value in UNITS.items():
        if value.upper() == str(name).upper():
            return code
    raise ValueError("unknown temperature unit %r" % (name,))


#: The shortest and the longest sampling interval the app writes.  The
#: manual: with an interval of 00:00:00 the auto recording is switched off,
#: and a meter that does not record does not report either.
MIN_INTERVAL = 1
MAX_INTERVAL = 86400


def encode_value(field, value):
    """The value of a field as it is written to the meter.

    The flags become 0 or 1, the interval a number of seconds and the unit
    its code (a name like ``"F"`` or the code itself).  The value that is
    read back has the same shape, so the two can be compared.

    A value the meter must not get raises :class:`ValueError` - this is the
    one place that knows the limits.
    """
    if field not in WRITABLE_FIELDS:
        raise ValueError("the setting %r cannot be written" % (field,))
    if field == "unit":
        if isinstance(value, int) and not isinstance(value, bool):
            if value not in UNITS:
                raise ValueError("unknown temperature unit %r" % (value,))
            return value
        return unit_code(value)
    if field in FLAG_FIELDS:
        return 1 if value else 0
    seconds = int(value)
    if seconds < MIN_INTERVAL:
        raise ValueError("the interval has to be at least one second: an "
                         "interval of 0 switches the meter's auto recording off")
    if seconds > MAX_INTERVAL:
        raise ValueError("the interval can be at most %d seconds" % MAX_INTERVAL)
    return seconds


def write_payload(field, value):
    """The payload of the 0x43 write that sets ``field`` to ``value``.

    ``value`` is in the shape :func:`encode_value` takes.
    """
    code = encode_value(field, value)
    return protocol.cmd_set_setting_payload(SETTING_IDS[field], _block(field, code))


def decode_write(payload):
    """The ``(field, value)`` a 0x43 write payload sets.

    The inverse of :func:`write_payload` - the synthetic meter uses it, so
    it reads the writes with the same layout the app writes them with.
    ``(None, None)`` for an id that is not known.
    """
    if len(payload) < 16 or payload[0] != protocol.CMD_SET_SETTING:
        raise ValueError("not a 0x43 write")
    setting_id = struct.unpack_from(">H", payload, 1)[0]
    block = payload[3:16]
    for field, known in SETTING_IDS.items():
        if known == setting_id:
            offset = BLOCK_OFFSETS[field]
            if FIELD_WIDTHS.get(field, 1) == 4:
                return field, struct.unpack_from(">I", block, offset)[0]
            return field, block[offset]
    return None, None


def _block(field, code):
    """The 13-byte value block that writes ``code`` to ``field``."""
    block = bytearray(13)
    offset = BLOCK_OFFSETS[field]
    if FIELD_WIDTHS.get(field, 1) == 4:
        struct.pack_into(">I", block, offset, int(code) & 0xFFFFFFFF)
    else:
        block[offset] = int(code) & 0xFF
    return bytes(block)


def value_of(field, value):
    """The value of a field as the UI shows it.

    The unit is shown as its name and the flags as booleans; everything
    else is the number the meter keeps.
    """
    if field == "unit":
        return unit_name(value)
    if field in FLAG_FIELDS:
        return bool(value)
    return value


def to_celsius(value, unit):
    """Convert a value of the device unit into degrees Celsius."""
    if unit == "F":
        return (value - 32.0) * 5.0 / 9.0
    if unit == "K":
        return value - 273.15
    return value


class Settings:
    """The settings of the meter, as they were read back."""

    __slots__ = FIELDS + ("raw",)

    def __init__(self, hold=0, bluetooth=0, auto_power_off=0, interval=1,
                 measure_mode=2, unit=0, difference_mode=0, mains_frequency=0,
                 raw=b""):
        self.hold = hold
        self.bluetooth = bluetooth
        self.auto_power_off = auto_power_off
        self.interval = interval
        self.measure_mode = measure_mode
        self.unit = unit
        self.difference_mode = difference_mode
        self.mains_frequency = mains_frequency
        self.raw = raw

    # -- decoding --------------------------------------------------------

    @classmethod
    def decode(cls, payload):
        """Decode a settings payload (the body of a 0x06 answer)."""
        if not payload or payload[0] != protocol.RESP_SETTING:
            raise ValueError("not a settings payload")
        if len(payload) < 17:
            raise ValueError("settings payload must be 17 bytes")
        return cls(
            hold=payload[PAYLOAD_OFFSETS["hold"]],
            bluetooth=payload[PAYLOAD_OFFSETS["bluetooth"]],
            auto_power_off=payload[PAYLOAD_OFFSETS["auto_power_off"]],
            interval=struct.unpack_from(">I", payload, PAYLOAD_OFFSETS["interval"])[0],
            measure_mode=payload[PAYLOAD_OFFSETS["measure_mode"]],
            unit=payload[PAYLOAD_OFFSETS["unit"]],
            difference_mode=payload[PAYLOAD_OFFSETS["difference_mode"]],
            mains_frequency=payload[PAYLOAD_OFFSETS["mains_frequency"]],
            raw=bytes(payload),
        )

    def encode(self):
        """The settings payload (the body of a 0x06 answer) of these settings.

        The inverse of :meth:`decode`.  The bytes nobody knows the meaning of
        are taken from the payload that was decoded, if there was one.
        """
        payload = bytearray(self.raw) if len(self.raw) >= 17 else bytearray(17)
        payload[0] = protocol.RESP_SETTING
        for field in FIELDS:
            offset = PAYLOAD_OFFSETS[field]
            value = getattr(self, field)
            if FIELD_WIDTHS.get(field, 1) == 4:
                struct.pack_into(">I", payload, offset, int(value) & 0xFFFFFFFF)
            else:
                payload[offset] = int(value) & 0xFF
        return bytes(payload)

    # -- presentation ----------------------------------------------------

    def to_dict(self):
        """A JSON friendly description of the settings."""
        return {
            "hold": bool(self.hold),
            "bluetooth": bool(self.bluetooth),
            "auto_power_off": bool(self.auto_power_off),
            "interval": self.interval,
            "measure_mode": self.measure_mode,
            "measure_mode_name": MEASURE_MODES.get(self.measure_mode, "?"),
            "unit": unit_name(self.unit),
            "difference_mode": self.difference_mode,
            "difference_mode_name": DIFFERENCE_MODES.get(self.difference_mode, "?"),
            "mains_frequency": self.mains_frequency,
            "mains_frequency_name": MAINS_FREQUENCIES.get(self.mains_frequency, "?"),
        }

    def get(self, field):
        """The value of one field."""
        return getattr(self, field)

    def __repr__(self):
        return ("<Settings hold=%d bluetooth=%d interval=%d unit=%s>"
                % (self.hold, self.bluetooth, self.interval, unit_name(self.unit)))
