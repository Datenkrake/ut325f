"""Link abstraction: the transport session between the app and the meter.

A *Link* moves framed messages between the app and the meter.  It does not
know anything about the meaning of the frames - the protocol layer
(:mod:`ut325f.protocol`) and the device layer (:mod:`ut325f.device`) do that.

Three transports implement this interface:

``serial_link``
    The meter's USB link (CH340, 115200 8N1).
``ble_link``
    The meter's Bluetooth LE link (BlueZ over D-Bus).
``simulator``
    A synthetic meter for the simulator mode and the tests.

The blocking parts of a transport (reading a serial port, a D-Bus main loop)
run in a worker thread and hand their frames to an asyncio queue, so the
rest of the app stays single threaded and ordered.

The link also owns its own state machine:

    DISCONNECTED --connect--> CONNECTING --ok--> CONNECTED
    CONNECTED --no frame for max(5s, 3x interval)--> STALE
    STALE --no frame for 10s more--> RECONNECTING --ok--> CONNECTED
    any --exception--> ERROR --backoff--> RECONNECTING

The reconnect backoff is 1, 2, 4, 8, 16 and 30 seconds and is reset after a
frame arrived.
"""

import asyncio
import enum
import struct
import time
from collections import deque

from .. import protocol

#: Per-channel status byte: a thermocouple is attached to the channel.
PROBE_ATTACHED = protocol.PROBE_ATTACHED
#: Per-channel status byte: no thermocouple is attached to the channel.
PROBE_MISSING = protocol.PROBE_MISSING

#: The backoff of the reconnect, in seconds.
BACKOFF = (1, 2, 4, 8, 16, 30)


class LinkState(enum.Enum):
    """The state of a link."""

    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    STALE = "stale"
    RECONNECTING = "reconnecting"
    ERROR = "error"

    def __str__(self):
        return self.value


class LinkError(Exception):
    """The link could not be opened or died while it was open."""


class LinkClosed(LinkError):
    """The link was closed while an operation was pending."""


class Frame:
    """One framed message.

    ``raw`` is the frame as it came off the wire, ``body`` the payload
    without the checksum (the first byte is the response type) and
    ``received_at`` the time the frame arrived.
    """

    __slots__ = ("raw", "body", "received_at")

    def __init__(self, raw, received_at=None):
        self.raw = raw
        self.body = protocol.frame_body(raw)
        self.received_at = time.time() if received_at is None else received_at

    @property
    def type(self):
        """The response type byte."""
        return self.body[0] if self.body else None

    def __repr__(self):
        return "<Frame type=0x%02x len=%d>" % (self.type or 0, len(self.raw))


class Sample:
    """One decoded measurement frame.

    ``t`` is the wall clock time the frame was received, ``ch`` the four
    channel values, ``aux`` the unidentified auxiliary value and ``probe``
    the four thermocouple flags.
    """

    __slots__ = ("t", "ch", "aux", "probe", "unit")

    def __init__(self, t, ch, aux, probe, unit="C"):
        self.t = t
        self.ch = list(ch)
        self.aux = aux
        self.probe = list(probe)
        self.unit = unit

    def to_celsius(self, value):
        """Convert a value of the device unit into degrees Celsius."""
        if self.unit == "F":
            return (value - 32.0) * 5.0 / 9.0
        if self.unit == "K":
            return value - 273.15
        return value

    def to_dict(self):
        return {
            "t": self.t,
            "ch": list(self.ch),
            "aux": self.aux,
            "probe": list(self.probe),
            "unit": self.unit,
        }

    def __repr__(self):
        return "<Sample %s ch=%s aux=%.3f>" % (self.unit, self.ch, self.aux)


class FrameBuffer:
    """Resynchronising buffer for the meter's byte stream.

    A notification may carry only a part of a frame and the link may drop a
    byte.  The buffer therefore looks for the sync marker, waits for the whole
    frame and hands out only frames whose checksum is correct - a frame with
    a broken checksum is dropped and the buffer resynchronises on the next
    sync marker.
    """

    #: The biggest frame the meter sends: a record block of 32 records.
    MAX_FRAME = 4096

    def __init__(self):
        self._buffer = bytearray()
        self.bad_frames = 0

    def feed(self, chunk):
        """Add bytes to the buffer and yield the frames that are complete."""
        self._buffer.extend(chunk)
        while True:
            index = self._buffer.find(protocol.SYNC)
            if index < 0:
                # Keep the last byte: it may be the start of a sync marker.
                if len(self._buffer) > 1:
                    del self._buffer[:-1]
                break
            if index:
                del self._buffer[:index]
            if len(self._buffer) < 4:
                break
            length = struct.unpack_from(">H", self._buffer, 2)[0]
            if length < 2 or length > self.MAX_FRAME:
                # The length is corrupt - resync on the next sync marker.
                self.bad_frames += 1
                del self._buffer[:2]
                continue
            if len(self._buffer) >= 5 and not self._length_is_known(length,
                                                                  self._buffer[4]):
                # The length belongs to no frame of this type: the sync
                # marker was found in the middle of a frame.  Waiting for
                # the rest of it would swallow the good frames behind it,
                # so the marker is dropped and the buffer looks for the
                # next one.
                self.bad_frames += 1
                del self._buffer[:2]
                continue
            end = 4 + length
            if len(self._buffer) < end:
                break
            frame = bytes(self._buffer[:end])
            if not protocol.checksum_ok(frame):
                # The frame is corrupt.  Only the sync marker is dropped, so
                # the buffer finds the next one - a dropped byte would
                # otherwise swallow the frames that follow.
                self.bad_frames += 1
                del self._buffer[:2]
                continue
            del self._buffer[:end]
            yield frame

    @staticmethod
    def _length_is_known(length, rtype):
        """True when the length of the frame is one the meter sends.

        The response type is the first byte of the payload, so it is known
        as soon as the header is complete.  A frame whose type is not in
        :data:`protocol.FRAME_LENGTHS` is accepted with any length: the
        meter may send types this version does not know yet.
        """
        expected = protocol.FRAME_LENGTHS.get(rtype)
        return expected is None or expected == length


class Link:
    """Base class of all transports.

    A link is used from one asyncio event loop only.  Subclasses implement
    :meth:`_open`, :meth:`_close` and :meth:`_write` and push the frames they
    receive into :meth:`push_frame`.
    """

    #: The name of the transport ("usb", "ble" or "simulator").
    transport = "?"

    #: Whether a stale link is reopened.  A serial port that is open but
    #: quiet is not broken - reopening it only puts the USB link under
    #: strain, so the serial transport does not do it.  A Bluetooth link
    #: does: the meter may have walked out of range.
    reopen_on_stale = True

    def __init__(self, on_frame=None, on_state=None):
        self._loop = None
        self._queue = asyncio.Queue()
        self._state = LinkState.DISCONNECTED
        self._error = None
        self._on_frame = on_frame
        self._on_state = on_state
        self._last_frame_at = None
        self._opened_at = None
        self._frame_count = 0
        self._frame_times = deque(maxlen=200)
        self._measure_times = deque(maxlen=200)
        self._raw_frames = deque(maxlen=200)
        self._produced_times = deque(maxlen=200)
        self._supervisor = None
        self._closed = True
        self._backoff_index = 0
        #: The sampling interval of the meter, used for the stale timeout.
        self.interval = 1.0

    # -- state ----------------------------------------------------------

    @property
    def state(self):
        return self._state

    @property
    def error(self):
        return self._error

    @property
    def last_frame_at(self):
        return self._last_frame_at

    @property
    def frame_count(self):
        return self._frame_count

    @property
    def connected(self):
        return self._state is LinkState.CONNECTED

    @property
    def bad_frames(self):
        """The number of frames that did not survive the checksum.

        The link drops them and resynchronises on the next sync marker, so
        they are invisible unless somebody counts them.  A number that grows
        means the USB link is losing bytes.
        """
        buffer = getattr(self, "_buffer", None)
        return buffer.bad_frames if buffer is not None else 0

    def age(self):
        """Seconds since the last frame, or ``None`` if none arrived yet."""
        if self._last_frame_at is None:
            return None
        return time.time() - self._last_frame_at

    def silence(self):
        """How long the link has been quiet.

        Before the first frame arrives the silence is measured from the
        moment the link was opened - the meter needs a moment to say
        anything, and a link that is still waiting for its first frame is
        not stale.
        """
        if self._last_frame_at is not None:
            return time.time() - self._last_frame_at
        if self._opened_at is not None:
            return time.time() - self._opened_at
        return None

    def rate(self, window=10.0):
        """The rate of the measurement frames over the last seconds.

        Only the measurement frames are counted - the answers to the
        commands are not part of the stream of readings.  ``None`` when
        there is nothing to count yet.

        The frames of a burst arrive within a millisecond of each other, so
        the span of the counted frames says nothing about the rate of the
        meter.  The rate is then taken from the span of the *window*: the
        frames were produced over that time, no matter when they arrived.
        """
        now = time.time()
        recent = [stamp for stamp in self._measure_times if now - stamp <= window]
        if len(recent) < 2:
            return None
        span = recent[-1] - recent[0]
        if span < window / 20.0:
            # The frames arrived in a burst: they were produced over the
            # whole window, not within the millisecond they arrived in.
            span = min(window, max(span, now - recent[0]))
            if span <= 0:
                return None
        return (len(recent) - 1) / span

    def stale_after(self):
        """How long the link may be silent before it counts as stale.

        The meter sends its frames in bursts - they pile up in the buffer of
        the USB link and arrive together, sometimes with a long pause in
        between.  The threshold is therefore generous: a link that was
        talking a moment ago is not stale because it is quiet for a few
        seconds.

        The meter also only sends a frame when the measurement changes, so
        a steady reading is quiet for minutes at a time.  That is not a
        broken link - the meter is simply not saying anything.
        """
        return max(60.0, 10.0 * (self.interval or 1.0))

    def set_state(self, state, error=None):
        """Change the state and notify the listener."""
        if state is self._state and error == self._error:
            return
        self._state = state
        self._error = error
        if self._on_state is not None:
            self._on_state(state, error)

    def set_state_listener(self, callback):
        """Register the callback that is told about every state change."""
        self._on_state = callback

    def notify_error(self, message):
        """Report that the transport died."""
        self.set_state(LinkState.ERROR, message)

    # -- life cycle -----------------------------------------------------

    async def open(self):
        """Open the transport and start the supervisor."""
        self._loop = asyncio.get_running_loop()
        self._closed = False
        self._backoff_index = 0
        await self._open_once(LinkState.CONNECTING)
        if self._supervisor is None:
            self._supervisor = asyncio.create_task(self._supervise(),
                                                   name="ut325f-link-%s" % self.transport)

    async def _open_once(self, state):
        """One attempt to open the transport."""
        self.set_state(state)
        # The clock of the frames starts with the new transport: without this
        # the link would be stale right after the reconnect, because the age
        # of the last frame of the *old* transport is still counted.
        self._last_frame_at = None
        self._opened_at = time.time()
        try:
            await self._open()
        except Exception as exc:
            self.set_state(LinkState.ERROR, str(exc))
            raise
        self.set_state(LinkState.CONNECTED)
        self._error = None

    async def close(self):
        """Close the transport and stop the supervisor."""
        self._closed = True
        if self._supervisor is not None:
            self._supervisor.cancel()
            try:
                await self._supervisor
            except asyncio.CancelledError:
                pass
            self._supervisor = None
        try:
            await self._close()
        except Exception:
            pass
        self.set_state(LinkState.DISCONNECTED)
        # The end of the frame stream.
        self._queue.put_nowait(None)

    async def _supervise(self):
        """Watch the link and reconnect when it dies."""
        try:
            while not self._closed:
                await asyncio.sleep(0.5)
                await self._check_state()
        except asyncio.CancelledError:
            pass

    async def _check_state(self):
        """One step of the state machine."""
        silence = self.silence()
        if self._error is not None and self._state in (LinkState.CONNECTED,
                                                       LinkState.STALE):
            # The transport reported a failure - the port is gone.  That is
            # not a quiet meter, so the transport is opened again: this is
            # what happens when the cable is pulled and plugged in again.
            await self._reconnect()
            return
        if self._state is LinkState.CONNECTED:
            if silence is None or silence > self.stale_after():
                # No frame since the link was opened, or none for a while:
                # the meter is quiet.  That is not a broken transport, so the
                # port is not torn down - the reset to the known state is
                # what brings a quiet meter back.
                self.set_state(LinkState.STALE)
            return
        if self._state is LinkState.STALE:
            if silence is not None and silence <= self.stale_after():
                # The meter is talking again - it sends when the value
                # changes, so a quiet link comes back on its own.
                self.set_state(LinkState.CONNECTED)
                return
            if not self.reopen_on_stale:
                # The transport is fine, the meter is quiet.  Wait for the
                # user (or the device layer) to do something about it.
                return
            if silence is None or silence > self.stale_after() + 10.0:
                await self._reconnect()
            return
        if self._state is LinkState.ERROR:
            await self._reconnect()

    async def _reconnect(self):
        """Open the transport again, waiting for the backoff."""
        delay = BACKOFF[min(self._backoff_index, len(BACKOFF) - 1)]
        self._backoff_index = min(self._backoff_index + 1, len(BACKOFF) - 1)
        self.set_state(LinkState.RECONNECTING)
        try:
            await self._close()
        except Exception:
            pass
        await asyncio.sleep(delay)
        if self._closed:
            return
        try:
            await self._open_once(LinkState.RECONNECTING)
        except Exception:
            # The supervisor tries again after the next backoff.
            pass

    def _frame_arrived(self):
        """Called for every frame - resets the backoff."""
        self._backoff_index = 0

    # -- traffic --------------------------------------------------------

    async def write(self, payload):
        """Send a payload (the command byte first) to the meter."""
        if self._closed:
            raise LinkError("the link is not open")
        frame = protocol.build_frame(payload)
        await self._write(frame)

    async def frames(self):
        """Yield the frames the meter sends, one by one.

        Every frame comes with the time the meter produced it, so the
        consumer can place it correctly even when the frames arrive in a
        burst.
        """
        while True:
            item = await self._queue.get()
            if item is None:
                return
            yield item

    def push_frame(self, raw, produced_at=None):
        """Hand a received frame to the consumer (called from a worker thread).

        ``produced_at`` is the time the meter made the measurement.  It is
        given when the frames arrive in a burst: the meter sends its frames
        in packets, and all of them would otherwise land on the same point
        of the graph.
        """
        now = time.time()
        self._last_frame_at = now
        self._frame_count += 1
        self._frame_times.append(now)
        self._raw_frames.append(raw)
        if raw and raw[4:5] == bytes([protocol.RESP_MEASUREMENT]):
            # A measurement frame - the stream of readings.
            self._measure_times.append(now)
        self._frame_arrived()
        if self._on_frame is not None:
            try:
                self._on_frame(raw)
            except Exception:
                pass
        stamp = now if produced_at is None else produced_at
        self._produced_times.append(stamp)
        if self._loop is not None:
            try:
                self._loop.call_soon_threadsafe(self._queue.put_nowait, (raw, stamp))
            except RuntimeError:  # the loop is gone
                pass

    def push_frames(self, frames, interval=None):
        """Hand a burst of frames to the consumer.

        The meter measures every ``interval`` seconds and sends the frames
        in packets.  The frames of a burst were therefore produced one
        interval apart, ending with the frame that arrived now - so they
        get the times they would have had if they had come one by one.

        The meter does not always measure that slowly.  While the
        measurement changes it measures as fast as it can - a burst of 57
        frames arrived within five seconds on 2026-12-02 - and then the
        frames of a burst are a fraction of a second apart.  The rate the
        link measured says how fast that is; the frames are never spread
        further apart than the sampling interval, so a quiet meter keeps
        its one frame per interval.
        """
        if not frames:
            return
        if interval is None:
            interval = self.interval or 1.0
        rate = self.rate()
        if rate:
            interval = min(interval, 1.0 / rate)
        now = time.time()
        count = len(frames)
        for index, raw in enumerate(frames):
            produced = now - (count - 1 - index) * interval
            self.push_frame(raw, produced)

    def _recent(self, count):
        """The last frames with the times the meter made them."""
        return list(zip(self._produced_times, self._raw_frames, strict=False))[-count:]

    # -- to be implemented by the transports ----------------------------

    async def _open(self):
        raise NotImplementedError

    async def _close(self):
        raise NotImplementedError

    async def _write(self, frame):
        raise NotImplementedError
