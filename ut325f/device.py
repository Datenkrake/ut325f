"""The device layer: the meter seen as an object with named operations.

The meter answers a command with a frame whose type says what it is, and it
pushes measurement frames on its own the whole time.  The two are interleaved
on the wire, so an answer is matched by its **response type**, never by the
order in which the frames arrive.

The commands go out one at a time: the wire is held from the write until the
answer arrived, so two commands cannot interleave and a record download
cannot be interrupted by a settings write.  The meter answers within a frame
period (measured on 2026-12-02: 15 of 15 commands within 0.4 s), so the
default timeout is a few seconds.
"""

import asyncio
import logging
import time

from . import protocol
from . import settings as settings_module
from .link.base import Frame, LinkError, Sample

LOG = logging.getLogger("ut325f.device")


class DeviceError(Exception):
    """The meter did not do what was asked."""


class DeviceTimeout(DeviceError):
    """The meter did not answer in time."""


class DeviceBusy(DeviceError):
    """Another command is running on the link."""


class _Waiter:
    """A queue of the frames of one or more response types."""

    def __init__(self, types):
        self.types = set(types)
        self.queue = asyncio.Queue()

    def wants(self, frame):
        return frame.type in self.types


class Device:
    """The meter, driven over a :class:`~ut325f.link.base.Link`.

    ``on_sample`` is called with every :class:`Sample`, ``on_state`` with
    every change of the link state - both in the event loop.
    """

    def __init__(self, link, timeout=5.0, on_sample=None, on_state=None):
        self.link = link
        self.timeout = timeout
        self.on_sample = on_sample
        self.on_state = on_state
        self._pump = None
        self._waiters = []
        self._wire = asyncio.Lock()
        self._unit = "C"
        self._recording = False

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
        except Exception:  # pragma: no cover - defensive
            LOG.exception("the frame pump stopped")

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
            decoded = protocol.decode_measurement(frame.body)
        except ValueError:
            return
        sample = Sample(
            t=frame.received_at,
            ch=decoded["ch"],
            aux=decoded["aux"],
            probe=[byte == protocol.PROBE_ATTACHED for byte in decoded["status"]],
            unit=self._unit,
        )
        if self.on_sample is not None:
            # A consumer that fails must not stop the frames for everyone.
            try:
                self.on_sample(sample)
            except Exception:
                LOG.exception("the sample consumer failed")

    # -- the wire -------------------------------------------------------

    async def request(self, payload, want_type, timeout=None):
        """Send a command and return its answer.

        ``want_type`` is the response type of the answer.  Raises
        :class:`DeviceTimeout` when it does not come.
        """
        timeout = self.timeout if timeout is None else timeout
        waiter = _Waiter([want_type])
        self._waiters.append(waiter)
        try:
            async with self._wire:
                await self.link.write(payload)
                try:
                    return await asyncio.wait_for(waiter.queue.get(), timeout)
                except TimeoutError:
                    raise DeviceTimeout(
                        "the meter did not answer the command 0x%02x within %.1f s"
                        % (payload[0], timeout)) from None
        finally:
            self._waiters.remove(waiter)

    async def send(self, payload):
        """Send a command that the meter does not answer."""
        async with self._wire:
            await self.link.write(payload)

    async def transfer(self, payload, types, timeout=5.0):
        """Send a command and yield the frames of the transfer it starts.

        The wire is held for the whole transfer.  ``timeout`` is the time to
        wait for the **next** frame, so a long download does not time out
        while it is still delivering.  The caller decides when it is over.
        """
        waiter = _Waiter(types)
        self._waiters.append(waiter)
        try:
            async with self._wire:
                await self.link.write(payload)
                while True:
                    try:
                        frame = await asyncio.wait_for(waiter.queue.get(), timeout)
                    except TimeoutError:
                        raise DeviceTimeout("the transfer timed out") from None
                    yield frame
        finally:
            self._waiters.remove(waiter)

    # -- reading --------------------------------------------------------

    async def device_info(self, timeout=None):
        """The name and the firmware of the meter."""
        frame = await self.request(bytes([protocol.CMD_DEVICE_INFO]),
                                   protocol.RESP_DEVICE_INFO, timeout=timeout)
        name, major, minor = protocol.decode_device_info(frame.body)
        return {"name": name, "firmware_major": major, "firmware_minor": minor}

    async def read_settings(self, timeout=None):
        """Read the settings of the meter (0x35)."""
        frame = await self.request(bytes([protocol.CMD_READ_SETTING]),
                                   protocol.RESP_SETTING, timeout=timeout)
        settings = settings_module.Settings.decode(frame.body)
        # The samples carry the unit the meter is set to.
        self._unit = settings_module.unit_name(settings.unit)
        return settings

    async def record_count(self, timeout=None):
        """The number of stored records."""
        frame = await self.request(bytes([protocol.CMD_GET_RECORD_COUNT]),
                                   protocol.RESP_RECORD_COUNT, timeout=timeout)
        return protocol.decode_record_count(frame.body)

    async def read_state(self, timeout=None):
        """The device info, the settings and the record count.

        A part the meter did not answer is ``None``; the others are still
        read.
        """
        async def part(read):
            try:
                return await read(timeout=timeout)
            except DeviceTimeout:
                return None

        info = await part(self.device_info)
        settings = await part(self.read_settings)
        count = await part(self.record_count)
        return info, settings, count

    # -- writing --------------------------------------------------------

    async def write_settings(self, values, timeout=None):
        """Write settings and read them back once.

        ``values`` maps a field of :data:`settings.WRITABLE_FIELDS` to its
        value (``True``/``"F"``/``60`` - see :func:`settings.encode_value`).
        Every write goes out, in the order of ``values``; then the settings
        are read back and compared.

        Returns ``(settings, problems)``: the settings that were read back
        (``None`` when the meter did not answer) and a description of every
        field that did not take its value.  A value the meter must not get
        raises :class:`ValueError` before anything is sent.
        """
        wanted = {field: settings_module.encode_value(field, value)
                  for field, value in values.items()}
        if not wanted:
            return None, []
        for field, value in values.items():
            await self.send(settings_module.write_payload(field, value))
        try:
            updated = await self.read_settings(timeout=timeout)
        except DeviceTimeout as exc:
            return None, [str(exc)]
        problems = []
        for field, code in wanted.items():
            current = updated.get(field)
            if current != code:
                problems.append(
                    "the meter did not take the new %s (wanted %s, it still has %s)"
                    % (field, settings_module.value_of(field, code),
                       settings_module.value_of(field, current)))
        return updated, problems

    async def set_clock(self, when=None):
        """Set the clock of the meter (the local time when ``when`` is None)."""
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
        """Whether this app started the device recording.

        The meter has no command that reports it, so this is what the app
        did, not what the meter says.
        """
        return self._recording

    async def erase_records(self):
        """Erase the stored records - destructive!"""
        await self.send(bytes([protocol.CMD_ERASE_RECORDS]))

    async def reset_settings(self):
        """Reset the settings to the factory default.

        Destructive: on 2026-12-01 the stored records were gone after it.
        """
        await self.send(bytes([protocol.CMD_RESET_SETTINGS]))


__all__ = ["Device", "DeviceError", "DeviceTimeout", "DeviceBusy", "LinkError"]
