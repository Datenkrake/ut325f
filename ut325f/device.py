"""The device layer: the meter seen as an object with named operations.

The meter answers a command with a frame whose type says what it is, and it
pushes measurement frames on its own the whole time.  The two are interleaved
on the wire, so an answer is matched by its **response type**, never by the
order in which the frames arrive.

The commands are serialised per link: while a record download is running, a
settings write waits for it, so the two cannot interleave on the wire.
"""

import asyncio
import time

from . import protocol
from . import settings as settings_module
from .link.base import Frame, LinkError, Sample


class DeviceError(Exception):
    """The meter did not do what was asked."""


class DeviceTimeout(DeviceError):
    """The meter did not answer in time."""


class DeviceBusy(DeviceError):
    """Another command is running on the link."""


class Waiter:
    """A queue of the frames of one or more response types."""

    def __init__(self, types):
        self.types = set(types)
        self.queue = asyncio.Queue()

    def wants(self, frame):
        return frame.type in self.types


class Device:
    """The meter, driven over a :class:`~ut325f.link.base.Link`."""

    def __init__(self, link, timeout=5.0, on_sample=None, on_state=None,
                 on_event=None):
        self.link = link
        self.timeout = timeout
        self.on_sample = on_sample
        self.on_state = on_state
        self.on_event = on_event
        self._pump = None
        self._waiters = []
        self._wire = asyncio.Lock()
        self._samples = asyncio.Queue(maxsize=1000)
        self._settings = None
        self._info = None
        self._recording = False
        self._unit = "C"

    # -- life cycle -----------------------------------------------------

    async def start(self):
        """Open the link and start the frame pump."""
        self.link.set_state_listener(self._link_state_changed)
        await self.link.open()
        self._pump = asyncio.create_task(self._pump_frames(), name="ut325f-pump")

    async def stop(self):
        """Stop the frame pump and close the link."""
        if self._pump is not None:
            self._pump.cancel()
            try:
                await self._pump
            except asyncio.CancelledError:
                pass
            self._pump = None
        await self.link.close()

    def _link_state_changed(self, state, error):
        if self.on_state is not None:
            self.on_state(state, error)

    # -- the frame pump -------------------------------------------------

    async def _pump_frames(self):
        """Read the frames of the link and hand them to whoever wants them."""
        try:
            async for raw, received_at in self.link.frames():
                self._dispatch(Frame(raw, received_at))
        except asyncio.CancelledError:
            raise
        except LinkError as exc:
            self._emit("error", {"message": str(exc)})
        except Exception as exc:  # pragma: no cover - defensive
            self._emit("error", {"message": str(exc)})

    def _dispatch(self, frame):
        """Give a frame to the waiters that asked for its type."""
        if frame.type == protocol.RESP_MEASUREMENT:
            self._handle_measurement(frame)
            return
        for waiter in list(self._waiters):
            if waiter.wants(frame):
                waiter.queue.put_nowait(frame)

    def _handle_measurement(self, frame):
        """Decode a measurement frame and hand the sample to the consumer."""
        try:
            sample = self.decode_sample(frame, self._unit)
        except ValueError:
            return
        if self.on_sample is not None:
            self.on_sample(sample)
        try:
            self._samples.put_nowait(sample)
        except asyncio.QueueFull:
            pass

    async def samples(self):
        """The decoded measurement frames, as they arrive."""
        while True:
            yield await self._samples.get()

    def _emit(self, kind, data):
        if self.on_event is not None:
            self.on_event(kind, data)

    # -- the wire -------------------------------------------------------

    def add_waiter(self, waiter):
        """Register a waiter for the frames of a transfer."""
        self._waiters.append(waiter)

    def remove_waiter(self, waiter):
        """Unregister a waiter."""
        if waiter in self._waiters:
            self._waiters.remove(waiter)

    async def request(self, payload, want_type, timeout=None):
        """Send a command and wait for its answer.

        ``want_type`` is the response type to wait for.  The frames of the
        other types keep flowing to their own waiters.
        """
        timeout = self.timeout if timeout is None else timeout
        waiter = Waiter([want_type])
        self.add_waiter(waiter)
        try:
            async with self._wire:
                await self.link.write(payload)
                try:
                    return await asyncio.wait_for(waiter.queue.get(), timeout)
                except TimeoutError:
                    raise DeviceTimeout(
                        "the meter did not answer within %.1f s" % timeout) from None
        finally:
            self.remove_waiter(waiter)

    async def send(self, payload):
        """Send a command that the meter does not answer."""
        async with self._wire:
            await self.link.write(payload)

    async def transfer(self, payload, types, timeout=5.0):
        """Send a command and collect the frames of a transfer.

        The wire is held for the whole transfer, so nothing else can be sent
        in between.  The frames are yielded as they arrive; the caller
        decides when the transfer is over.
        """
        waiter = Waiter(types)
        self.add_waiter(waiter)
        try:
            async with self._wire:
                await self.link.write(payload)
                deadline = time.monotonic() + timeout
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise DeviceTimeout("the transfer timed out")
                    try:
                        frame = await asyncio.wait_for(waiter.queue.get(), remaining)
                    except TimeoutError:
                        raise DeviceTimeout("the transfer timed out") from None
                    yield frame
        finally:
            self.remove_waiter(waiter)

    # -- the commands ---------------------------------------------------

    async def device_info(self, timeout=None):
        """The name and the firmware of the meter."""
        frame = await self.request(bytes([protocol.CMD_DEVICE_INFO]),
                                   protocol.RESP_DEVICE_INFO, timeout=timeout)
        name, major, minor = protocol.decode_device_info(frame.body)
        self._info = {"name": name, "firmware_major": major, "firmware_minor": minor}
        return self._info

    async def read_settings(self, timeout=None):
        """Read the settings of the meter (0x35)."""
        frame = await self.request(bytes([protocol.CMD_READ_SETTING]),
                                   protocol.RESP_SETTING, timeout=timeout)
        self._settings = settings_module.Settings.decode(frame.body)
        self._unit = settings_module.unit_name(self._settings.unit)
        return self._settings


    async def write_setting(self, field, value, timeout=None):
        """Write one setting and read it back.

        The read back is what makes the write trustworthy: the layout of the
        value block is only partly confirmed, and a write to the wrong offset
        would leave the meter in a strange state.

        The write goes out even when the current settings are unknown - the
        value block only carries the field that is written, so the settings
        do not have to be read first.  That matters on a meter that does not
        answer: the write is the only way to change anything.
        """
        current = self._settings
        if current is None:
            try:
                current = await self.read_settings(timeout=timeout)
            except DeviceError:
                current = settings_module.Settings()
        payload = current.payload_for(field, value)
        await self.send(payload)
        await asyncio.sleep(0.2)
        updated = await self.read_settings(timeout=timeout)
        if updated.get(field) != value:
            raise DeviceError(
                "the meter did not take the new %s (wanted %r, it still has %r)"
                % (field, value, updated.get(field)))
        return updated

    async def set_interval(self, seconds, timeout=None):
        """Set the storage/sampling interval in seconds."""
        return await self.write_setting("interval", int(seconds), timeout=timeout)

    async def set_unit(self, unit, timeout=None):
        """Set the temperature unit ("C", "F" or "K")."""
        code = settings_module.unit_code(unit)
        return await self.write_setting("unit", code, timeout=timeout)

    async def set_hold(self, on, timeout=None):
        """Turn HOLD on or off."""
        return await self.write_setting("hold", 1 if on else 0, timeout=timeout)

    async def set_bluetooth(self, on, timeout=None):
        """Turn the meter's Bluetooth on or off."""
        return await self.write_setting("bluetooth", 1 if on else 0,
                                         timeout=timeout)

    async def set_clock(self, when=None):
        """Set the clock of the meter."""
        when = time.localtime() if when is None else when
        await self.send(protocol.cmd_set_rtc_payload(
            when.tm_year, when.tm_mon, when.tm_mday,
            when.tm_hour, when.tm_min, when.tm_sec))

    async def start_recording(self):
        """Start the device recording."""
        await self.send(protocol.cmd_recording_payload(True))
        self._recording = True

    async def stop_recording(self):
        """Stop the device recording."""
        await self.send(protocol.cmd_recording_payload(False))
        self._recording = False

    @property
    def recording(self):
        """Whether the device recording was started by this app."""
        return self._recording

    async def record_count(self):
        """The number of stored records."""
        frame = await self.request(bytes([protocol.CMD_GET_RECORD_COUNT]),
                                   protocol.RESP_RECORD_COUNT)
        return protocol.decode_record_count(frame.body)

    async def erase_records(self):
        """Erase the stored records - destructive!"""
        await self.send(bytes([protocol.CMD_ERASE_RECORDS]))

    async def reset_settings(self):
        """Reset the settings to the factory default (the records are kept)."""
        await self.send(bytes([protocol.CMD_RESET_SETTINGS]))

    # -- the measurements ------------------------------------------------

    def decode_sample(self, frame, unit="C"):
        """Decode a measurement frame into a :class:`Sample`."""
        decoded = protocol.decode_measurement(frame.body)
        status = decoded["status"]
        return Sample(
            t=frame.received_at,
            ch=decoded["ch"],
            aux=decoded["aux"],
            probe=[byte == protocol.PROBE_ATTACHED for byte in status],
            unit=unit,
        )
