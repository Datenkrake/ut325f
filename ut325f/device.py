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

    async def wait_for_frames(self, timeout=2.0, fresh=2.0):
        """Wait until the link is delivering frames.

        The USB link stalls now and then, and a command that is sent during
        a stall is lost - the meter simply does not see it.  A frame that
        arrived a moment ago means the link is awake and the command has a
        chance.

        The meter does not push frames all the time: it pushes them when
        the measurement changes (and it sleeps otherwise), so a quiet link
        is often the meter asleep and not a stalled one.  A command that is
        sent to a sleeping meter is not lost - the meter answers it when it
        wakes up.

        Returns True when the link is awake.
        """
        deadline = time.monotonic() + timeout
        while True:
            age = self.link.age()
            if age is not None and age <= fresh:
                return True
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(0.1)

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
                        "the meter did not answer the command 0x%02x within %.1f s"
                        % (payload[0], timeout)) from None
        finally:
            self.remove_waiter(waiter)

    async def send(self, payload):
        """Send a command that the meter does not answer."""
        async with self._wire:
            await self.link.write(payload)

    async def exchange(self, sends, wants, timeout=None):
        """Send commands and wait for their answers.

        ``sends`` is a list of payloads and ``wants`` the response types
        the answers have to have, in the order the caller expects them.
        The answers are matched by their **type**: the meter answers a
        command when the next burst of the measurement stream arrives, so
        everything is sent at once and one burst is enough for all of it.

        An answer that did not arrive is ``None``.
        """
        timeout = self.timeout if timeout is None else timeout
        waiters = {}
        for want in wants:
            waiters.setdefault(want, Waiter([want]))
        try:
            for waiter in waiters.values():
                self.add_waiter(waiter)
            async with self._wire:
                for payload in sends:
                    await self.link.write(payload)
                deadline = time.monotonic() + timeout
                answers = []
                for want in wants:
                    waiter = waiters[want]
                    remaining = max(0.0, deadline - time.monotonic())
                    frame = None
                    if remaining > 0:
                        try:
                            frame = await asyncio.wait_for(waiter.queue.get(),
                                                           remaining)
                        except TimeoutError:
                            frame = None
                    if frame is None:
                        # The answer may have arrived while another one was
                        # being waited for.
                        try:
                            frame = waiter.queue.get_nowait()
                        except asyncio.QueueEmpty:
                            frame = None
                    answers.append(frame)
                return answers
        finally:
            for waiter in waiters.values():
                self.remove_waiter(waiter)

    async def request_many(self, requests, timeout=None):
        """Send several commands and wait for their answers.

        ``requests`` is a list of ``(payload, response type)`` pairs.  The
        answers come back in the order of the requests; an answer that did
        not arrive is ``None``.
        """
        sends = [payload for payload, _want in requests]
        wants = [want for _payload, want in requests]
        return await self.exchange(sends, wants, timeout=timeout)

    async def transfer(self, payload, types, timeout=5.0):
        """Send a command and collect the frames of a transfer.

        The wire is held for the whole transfer, so nothing else can be sent
        in between.  The frames are yielded as they arrive; the caller
        decides when the transfer is over.

        ``timeout`` is the time to wait for the **next** frame.  A transfer
        of many blocks comes in bursts, and every frame that arrives gives
        the next one the full time again - otherwise the download of a
        meter with thousands of records would time out in the middle.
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
                    # The next frame gets the full time again.
                    deadline = time.monotonic() + timeout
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

    async def read_state(self, timeout=None):
        """Read the device info, the settings and the record count.

        The three commands are sent together: the meter answers a command
        when the next burst of the measurement stream arrives, so one burst
        is enough for all of them.  A part that was not answered is
        ``None``.
        """
        requests = [
            (bytes([protocol.CMD_DEVICE_INFO]), protocol.RESP_DEVICE_INFO),
            (bytes([protocol.CMD_READ_SETTING]), protocol.RESP_SETTING),
            (bytes([protocol.CMD_GET_RECORD_COUNT]), protocol.RESP_RECORD_COUNT),
        ]
        answers = await self.request_many(requests, timeout=timeout)
        info = settings = count = None
        if answers[0] is not None:
            name, major, minor = protocol.decode_device_info(answers[0].body)
            info = {"name": name, "firmware_major": major,
                    "firmware_minor": minor}
            self._info = info
        if answers[1] is not None:
            settings = settings_module.Settings.decode(answers[1].body)
            self._settings = settings
            self._unit = settings_module.unit_name(settings.unit)
        if answers[2] is not None:
            count = protocol.decode_record_count(answers[2].body)
        return info, settings, count

    async def write_setting(self, field, value, timeout=None, verify=True):
        """Write one setting.

        The write goes out even when the current settings are unknown - the
        value block only carries the field that is written, so the settings
        do not have to be read first.  That matters on a meter that does not
        answer: the write is the only way to change anything.

        With ``verify=True`` the settings are read back and the write is
        checked - that is what makes it trustworthy, because the layout of
        the value block is only partly confirmed and a write to the wrong
        offset would leave the meter in a strange state.  The read back
        waits for the next burst of the stream, so it is slow; the app
        verifies the whole target state with one read instead.
        """
        payload = settings_module.Settings().payload_for(field, value)
        await self.send(payload)
        if not verify:
            return None
        await asyncio.sleep(0.2)
        updated = await self.read_settings(timeout=timeout)
        if updated.get(field) != value:
            raise DeviceError(
                "the meter did not take the new %s (wanted %r, it still has %r)"
                % (field, value, updated.get(field)))
        return updated

    async def send_setting(self, field, value):
        """Write one setting without waiting for an answer.

        This is the blind path: the write goes out and nothing is read back,
        so it also works on a meter that does not answer at all.  Whether the
        meter took it is unknown - the caller has to find out later.
        """
        payload = settings_module.Settings().payload_for(field, value)
        await self.send(payload)

    async def write_settings(self, values, timeout=None):
        """Write several settings and read them back once.

        The writes go out together and the settings are read back once, the
        same way the target state does it: the meter answers a command when
        the next burst of the stream arrives, so a read after every write
        would cost a burst per write - and a burst can take half a minute.

        Returns ``(settings, problems)``: the settings as they were read
        back (``None`` when the meter did not answer) and the fields that
        did not take the value that was written.  Every write goes out, also
        when the meter stays silent - one field that does not take must not
        keep the others from being written.
        """
        payloads = []
        wanted = {}
        for field, value in values.items():
            encoded = settings_module.encode_value(field, value)
            payloads.append(settings_module.Settings().payload_for(field, encoded))
            wanted[field] = encoded
        if not payloads:
            return self._settings, []
        # The read is part of the batch: the meter only answers a command
        # that it was asked.
        payloads.append(bytes([protocol.CMD_READ_SETTING]))
        answers = await self.exchange(payloads, [protocol.RESP_SETTING],
                                       timeout=timeout)
        frame = answers[0] if answers else None
        if frame is None:
            return None, ["the meter did not answer the command 0x%02x"
                          % protocol.CMD_READ_SETTING]
        updated = settings_module.Settings.decode(frame.body)
        self._settings = updated
        self._unit = settings_module.unit_name(updated.unit)
        problems = []
        for field, encoded in wanted.items():
            current = updated.get(field)
            if current != encoded:
                problems.append(
                    "the meter did not take the new %s (wanted %s, it still has %s)"
                    % (field, settings_module.value_of(field, encoded),
                       settings_module.value_of(field, current)))
        return updated, problems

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

    async def set_auto_power_off(self, on, timeout=None):
        """Turn the meter's own auto power off on or off.

        With it on, the meter switches itself off after a while - and with
        the meter off, the USB link stops passing data.
        """
        return await self.write_setting("auto_power_off", 1 if on else 0,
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

    def note_recording(self, recording):
        """The device recording was started or stopped by the app.

        The target state starts the recording as part of its batch, so the
        flag has to be set here - otherwise the UI says "stopped" while the
        meter records.
        """
        self._recording = bool(recording)

    @property
    def recording(self):
        """Whether the device recording was started by this app."""
        return self._recording

    async def record_count(self, timeout=None):
        """The number of stored records."""
        frame = await self.request(bytes([protocol.CMD_GET_RECORD_COUNT]),
                                   protocol.RESP_RECORD_COUNT, timeout=timeout)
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
