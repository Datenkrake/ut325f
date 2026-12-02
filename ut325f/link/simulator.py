"""A synthetic UT325F, used by the simulator mode and by the tests.

The meter emulation answers the same commands as the real device and pushes
measurement frames at the same rate, so the app can be exercised end to end
without hardware.  The emulation is deliberately close to the real one: the
same framing, the same response types and the same settings layout.
"""

import asyncio
import math
import struct
import threading
import time

from .. import protocol
from .base import FrameBuffer, Link

#: How fast the synthetic meter pushes its frames.
FRAME_INTERVAL = 1.0


def make_measurement_frame(value=21.25, aux=None, probe=(True, False, False, False),
                           unit_scale=1.0):
    """Build a 56-byte measurement frame."""
    if aux is None:
        aux = value + 1.5
    status = bytes(protocol.PROBE_ATTACHED if flag else protocol.PROBE_MISSING
                   for flag in probe)
    payload = (bytes([protocol.RESP_MEASUREMENT])
               + struct.pack("<4f", value * unit_scale, 80.0835, 19.2343, 21.1638)
               + status
               + struct.pack("<4f", value * unit_scale, 80.0835, 19.2343, 21.1638)
               + bytes(4)
               + struct.pack("<f", aux)
               + bytes(5))
    return protocol.build_frame(payload)


def make_record(second=0, value=50.0, year=2026, month=11, day=28):
    """Build one 32-byte stored record."""
    body = bytearray()
    body += struct.pack("<H", 0)                       # checksum placeholder
    body += bytes([0, 0, 0, 0])                        # thermocouple types K,K,K,K
    body += bytes([0, 0, 3, 3])                        # decimal places
    body += bytes([year - 2000, month, day, 15, 45, second])
    body += struct.pack("<4f", value, value + 0.5, 19.2343, 21.1638)
    body = bytes(body)
    return struct.pack("<H", protocol.record_checksum(body)) + body[2:]


class SyntheticMeter:
    """The behaviour of the meter, without the wire.

    ``handle`` takes a request payload and returns the response payloads the
    meter would send back.  ``frame`` returns a measurement frame.
    """

    def __init__(self, records=64, unit=0, interval=1):
        self.records = [make_record(i % 60, 50.0 + i * 0.5) for i in range(records)]
        self.settings = {
            "hold": 0,
            "bluetooth": 1,
            "auto_power_off": 0,
            "interval": interval,
            "measure_mode": 2,
            "unit": unit,
            "difference_mode": 0,
            "mains_frequency": 0,
        }
        self.recording = False
        self.name = "UT325F SIM"
        self.firmware = (1, 5)
        self.t = 0.0

    # -- helpers --------------------------------------------------------

    def _settings_payload(self):
        body = bytearray(16)
        body[1] = self.settings["hold"]
        body[2] = self.settings["bluetooth"]
        body[3] = self.settings["auto_power_off"]
        body[8] = self.settings["interval"]
        body[9] = self.settings["measure_mode"]
        body[10] = self.settings["unit"]
        body[11] = self.settings["difference_mode"]
        body[12] = self.settings["mains_frequency"]
        return bytes([protocol.RESP_SETTING]) + bytes(body)

    def _apply_setting(self, setting_id, block):
        """Apply a 0x43 write to the settings.

        The block layout follows the hardware: HOLD is block[1], Bluetooth
        block[2], the auto power off block[3] and the interval a uint32 at
        block[5:9].
        """
        if setting_id == protocol.SETTING_HOLD:
            self.settings["hold"] = block[1]
        elif setting_id == protocol.SETTING_BLE:
            self.settings["bluetooth"] = block[2]
        elif setting_id == protocol.SETTING_AUTO_POWER_OFF:
            self.settings["auto_power_off"] = block[3]
        elif setting_id == protocol.SETTING_INTERVAL:
            self.settings["interval"] = struct.unpack_from(">I", block, 5)[0]
        elif setting_id == protocol.SETTING_UNIT:
            self.settings["unit"] = block[10]
        elif setting_id == protocol.SETTING_MAINS:
            self.settings["mains_frequency"] = block[12]

    # -- the wire -------------------------------------------------------

    def handle(self, payload):
        """The response payloads for one request payload."""
        if not payload:
            return []
        command = payload[0]
        if command == protocol.CMD_DEVICE_INFO:
            name = self.name.encode("latin1")[:20].ljust(20, b"\x00")
            return [bytes([protocol.RESP_DEVICE_INFO]) + name
                    + bytes([self.firmware[0], self.firmware[1]])]
        if command in (protocol.CMD_READ_SETTING, protocol.CMD_READ_INFO):
            return [self._settings_payload()]
        if command == protocol.CMD_GET_RECORD_COUNT:
            return [bytes([protocol.RESP_RECORD_COUNT])
                    + struct.pack(">I", len(self.records))]
        if command == protocol.CMD_READ_RECORDS:
            start, count = struct.unpack_from(">HH", payload, 1)
            out = []
            for index in range(start, start + count):
                chunk = b"".join(self._block_records(index))
                out.append(bytes([protocol.RESP_RECORD_BLOCK])
                           + struct.pack(">H", index) + chunk)
            out.append(bytes([protocol.RESP_FINISHED]))
            return out
        if command == protocol.CMD_SET_SETTING:
            setting_id = struct.unpack_from(">H", payload, 1)[0]
            self._apply_setting(setting_id, payload[3:16])
            return []
        if command == protocol.CMD_RECORDING:
            self.recording = bool(payload[1])
            return []
        if command == protocol.CMD_RESET_SETTINGS:
            # The factory default: the Bluetooth is off and the auto power
            # off is on - the meter switches itself off after ten minutes
            # without a button press (see PROTOCOL.md).
            self.settings.update({"hold": 0, "bluetooth": 0, "auto_power_off": 1,
                                  "interval": 1, "measure_mode": 2, "unit": 0,
                                  "difference_mode": 0, "mains_frequency": 0})
            return []
        if command == protocol.CMD_ERASE_RECORDS:
            self.records = []
            return []
        if command == protocol.CMD_SET_RTC:
            return []
        return []

    def frame(self, now=None):
        """The next measurement frame."""
        self.t += 1.0
        value = 21.25 + 2.0 * math.sin(self.t / 15.0)
        return make_measurement_frame(value)

    def _block_records(self, block_index):
        """The 32 records of one block."""
        out = []
        for offset in range(protocol.RECORDS_PER_BLOCK):
            position = block_index * protocol.RECORDS_PER_BLOCK + offset
            if position < len(self.records):
                out.append(self.records[position])
            else:
                out.append(make_record(position % 60, 50.0 + position * 0.5))
        return out


class SimulatorLink(Link):
    """A link that talks to a :class:`SyntheticMeter` in-process."""

    transport = "simulator"

    def __init__(self, meter=None, interval=FRAME_INTERVAL, on_frame=None, on_state=None):
        super().__init__(on_frame=on_frame, on_state=on_state)
        self.meter = meter if meter is not None else SyntheticMeter()
        self.interval = interval
        self._thread = None
        self._stop = threading.Event()
        self._buffer = FrameBuffer()

    async def _open(self):
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="ut325f-simulator",
                                        daemon=True)
        self._thread.start()

    async def _close(self):
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            await asyncio.to_thread(thread.join, 2.0)

    async def _write(self, frame):
        """A write is a request frame; the meter answers with its own frames."""
        body = protocol.frame_body(frame)
        if not body:
            return
        for payload in self.meter.handle(body):
            self.push_frame(protocol.build_frame(payload))

    def _run(self):
        while not self._stop.is_set():
            time.sleep(self.interval)
            if self._stop.is_set():
                return
            self.push_frame(self.meter.frame())
