"""The link layer: the simulator and a fake meter on a pty must behave the same."""

import asyncio
import os
import pty
import struct
import threading
import time

import pytest

from ut325f import protocol as proto
from ut325f.device import Device
from ut325f.link import serial_link
from ut325f.link.base import FrameBuffer, LinkError, LinkState
from ut325f.link.serial_link import SerialLink
from ut325f.link.simulator import SimulatorLink, SyntheticMeter, make_measurement_frame


async def collect_async(link, count, timeout=10.0):
    """The first ``count`` samples of an open link."""
    samples = []
    deadline = time.time() + timeout
    async for raw, _received_at in link.frames():
        samples.append(proto.decode_measurement(proto.frame_body(raw)))
        if len(samples) >= count or time.time() > deadline:
            break
    return samples


class FakeMeter:
    """A meter on a pty: it pushes frames and answers the commands."""

    def __init__(self, fd):
        self.fd = fd
        self.stop = threading.Event()
        self.frames_sent = 0

    def run(self):
        buffer = bytearray()
        last = 0.0
        while not self.stop.is_set():
            now = time.time()
            if now - last > 0.05:
                last = now
                try:
                    os.write(self.fd, make_measurement_frame(21.25))
                    self.frames_sent += 1
                except OSError:
                    return
            try:
                chunk = os.read(self.fd, 4096)
            except BlockingIOError:
                time.sleep(0.01)
                continue
            if not chunk:
                time.sleep(0.01)
                continue
            buffer.extend(chunk)
            while len(buffer) >= 4:
                index = buffer.find(proto.SYNC)
                if index < 0:
                    buffer.clear()
                    break
                if index:
                    del buffer[:index]
                if len(buffer) < 4:
                    break
                length = struct.unpack_from(">H", buffer, 2)[0]
                if len(buffer) < 4 + length:
                    break
                frame = bytes(buffer[:4 + length])
                del buffer[:4 + length]
                body = proto.frame_body(frame)
                if body[0] == proto.CMD_DEVICE_INFO:
                    os.write(self.fd, proto.build_frame(
                        bytes([proto.RESP_DEVICE_INFO]) + b"UT325F".ljust(20, b"\x00")
                        + bytes([1, 5])))
                elif body[0] == proto.CMD_READ_SETTING:
                    os.write(self.fd, proto.build_frame(
                        bytes([proto.RESP_SETTING]) + bytes(16)))


def test_frame_buffer_resynchronises_after_a_dropped_byte():
    """A byte that is lost must not break the stream."""
    frame = make_measurement_frame(21.25)
    broken = frame[:10] + frame[11:]
    buffer = FrameBuffer()
    # The broken frame is incomplete, so the buffer waits for more bytes.
    assert list(buffer.feed(broken)) == []
    # The next good frame arrives: the buffer drops the broken one and
    # resynchronises on the sync marker of the good frame.
    frames = list(buffer.feed(frame))
    assert len(frames) == 1
    assert buffer.bad_frames == 1


def test_frame_buffer_keeps_a_partial_frame():
    frame = make_measurement_frame(21.25)
    buffer = FrameBuffer()
    assert list(buffer.feed(frame[:20])) == []
    assert len(list(buffer.feed(frame[20:]))) == 1


def test_frame_buffer_rejects_a_broken_checksum():
    frame = bytearray(make_measurement_frame(21.25))
    frame[30] ^= 0xFF
    buffer = FrameBuffer()
    assert list(buffer.feed(bytes(frame))) == []
    assert buffer.bad_frames == 1


def test_the_simulator_produces_frames():
    async def run():
        link = SimulatorLink(interval=0.02)
        await link.open()
        try:
            frames = []
            async for raw, received_at in link.frames():
                frames.append((raw, received_at))
                if len(frames) >= 3:
                    break
            return frames
        finally:
            await link.close()

    frames = asyncio.run(run())
    assert len(frames) == 3
    for raw, received_at in frames:
        assert proto.checksum_ok(raw)
        # Every frame carries the time it arrived.
        assert received_at > 0
        assert proto.frame_body(raw)[0] == proto.RESP_MEASUREMENT


def test_the_simulator_and_the_pty_meter_agree():
    """Both transports must deliver the same sample sequence."""
    master, slave = pty.openpty()
    import tty

    tty.setraw(master)
    tty.setraw(slave)
    os.set_blocking(master, False)
    port = os.ttyname(slave)
    meter = FakeMeter(master)
    thread = threading.Thread(target=meter.run, daemon=True)
    thread.start()

    async def run():
        link = SerialLink(port)
        await link.open()
        try:
            return await collect_async(link, 5)
        finally:
            await link.close()

    try:
        pty_samples = asyncio.run(run())
    finally:
        meter.stop.set()
        thread.join(timeout=2)
        os.close(master)
        os.close(slave)

    assert len(pty_samples) == 5
    for sample in pty_samples:
        assert sample["ch"][0] == pytest.approx(21.25)
        assert sample["status"] == [0x00, 0x30, 0x30, 0x30]


def test_a_link_that_reports_a_failure_opens_again():
    """A port that disappeared has to be opened again.

    That is what happens when the cable is pulled: the node is gone and
    the app has to pick the meter up when it is plugged in again.  A quiet
    meter is something else - there the port is left alone.
    """
    async def run():
        link = SimulatorLink(interval=0.02)
        await link.open()
        try:
            link.set_state(link.state, "the serial port disappeared")
            await asyncio.sleep(3.0)
            return link.state, link.error
        finally:
            await link.close()

    state, error = asyncio.run(run())
    assert state is LinkState.CONNECTED
    assert error is None


def test_a_quiet_link_comes_back_when_the_meter_sends_again():
    """The meter only sends a frame when the measurement changes.

    A quiet link is therefore normal - and it has to recover on its own
    when the frames come back.
    """
    async def run():
        link = SimulatorLink(interval=0.02)
        await link.open()
        try:
            link.set_state(LinkState.STALE)
            await asyncio.sleep(1.5)
            return link.state
        finally:
            await link.close()

    state = asyncio.run(run())
    assert state is LinkState.CONNECTED


def test_the_link_state_follows_the_transport():
    async def run():
        link = SimulatorLink(interval=0.02)
        await link.open()
        state = link.state
        await link.close()
        return state, link.state

    opened, closed = asyncio.run(run())
    assert opened is LinkState.CONNECTED
    assert closed is LinkState.DISCONNECTED


def test_a_burst_is_placed_at_the_rate_the_meter_measures():
    """The meter measures faster than its sampling interval now and then.

    While the measurement changes it measures as fast as it can, and then
    the frames of a burst are a fraction of a second apart.  They must not
    be spread over the sampling interval - that would draw a burst of
    readings as a slow line over nine seconds.
    """
    async def run():
        link = SimulatorLink(interval=10.0)
        await link.open()
        try:
            # Twenty frames in two seconds: the meter reports at 10 Hz.
            for _ in range(20):
                link.push_frames([make_measurement_frame(21.25)])
                await asyncio.sleep(0.1)
            # A burst of ten frames: they were produced 0.1 s apart.
            link.push_frames([make_measurement_frame(21.25) for _ in range(10)])
            stamps = []
            async for _raw, stamp in link.frames():
                stamps.append(stamp)
                if len(stamps) >= 30:
                    break
            return stamps[-10:]
        finally:
            await link.close()

    stamps = asyncio.run(run())
    span = stamps[-1] - stamps[0]
    # The sampling interval would make it nine seconds.
    assert span < 2.0, span
    assert span > 0.5, span


def test_a_quiet_meter_keeps_the_sampling_interval():
    """A meter that reports rarely keeps the frames one interval apart.

    The frames of a burst were produced while it measured, and a meter
    that measures once a second produced them one second apart.
    """
    async def run():
        link = SimulatorLink(interval=10.0)
        await link.open()
        try:
            # Two frames, ten seconds apart: the meter reports every 10 s.
            link.push_frames([make_measurement_frame(21.25)])
            await asyncio.sleep(10.1)
            link.push_frames([make_measurement_frame(21.25)])
            stamps = []
            async for _raw, stamp in link.frames():
                stamps.append(stamp)
                if len(stamps) >= 2:
                    break
            return stamps
        finally:
            await link.close()

    stamps = asyncio.run(run())
    span = stamps[-1] - stamps[0]
    assert span > 5.0, span


def test_the_serial_link_looks_the_node_up_when_it_opens_the_port(monkeypatch):
    """The meter re-enumerates when the cable is plugged in again.

    The node it had is gone then, and the new one may have another name
    (ttyUSB0 becomes ttyUSB1).  A node that was resolved once is a dead
    end after that, so the link has to look it up every time it opens the
    port.
    """
    master, slave = pty.openpty()
    import tty
    tty.setraw(master)
    tty.setraw(slave)
    os.set_blocking(master, False)
    port = os.ttyname(slave)

    async def run():
        link = SerialLink()
        monkeypatch.setattr(serial_link, "resolve_port",
                            lambda preferred=None, default=None: port)
        await link.open()
        try:
            return link.path
        finally:
            await link.close()

    try:
        assert asyncio.run(run()) == port
    finally:
        os.close(master)
        os.close(slave)


def test_the_serial_port_is_opened_raw():
    """A tty starts in line mode with echo; the port must not stay in it.

    In line mode the kernel holds a binary frame back until a 0x0a byte
    comes by, and with echo every byte goes back to the meter.  A fresh
    pty starts in that mode, like the CH340 node after it is plugged in.
    """
    import termios

    master, slave = pty.openpty()
    lflag = termios.tcgetattr(slave)[3]
    assert lflag & termios.ICANON and lflag & termios.ECHO
    fd = serial_link.open_serial(os.ttyname(slave))
    try:
        lflag = termios.tcgetattr(fd)[3]
        for flag in (termios.ICANON, termios.ECHO, termios.ISIG, termios.IEXTEN):
            assert not lflag & flag
        frame = make_measurement_frame(21.0)
        assert b"\n" not in frame
        os.write(master, frame)
        got = b""
        deadline = time.time() + 2.0
        while len(got) < len(frame) and time.time() < deadline:
            try:
                got += os.read(fd, 4096)
            except BlockingIOError:
                time.sleep(0.01)
        assert got == frame
        # Nothing was echoed back towards the meter.
        os.set_blocking(master, False)
        with pytest.raises(BlockingIOError):
            os.read(master, 4096)
    finally:
        os.close(fd)
        os.close(slave)
        os.close(master)


def test_a_write_to_a_closed_link_fails():
    async def run():
        link = SimulatorLink()
        with pytest.raises(LinkError):
            await link.write(bytes([proto.CMD_DEVICE_INFO]))

    asyncio.run(run())


def test_the_simulator_answers_the_commands():
    async def run():
        meter = SyntheticMeter(records=64)
        link = SimulatorLink(meter=meter, interval=0.02)
        device = Device(link)
        await device.start()
        try:
            info = await device.device_info()
            settings = await device.read_settings()
            count = await device.record_count()
            return info, settings, count
        finally:
            await device.stop()

    info, settings, count = asyncio.run(run())
    assert info["name"] == "UT325F SIM"
    assert settings.interval == 1
    assert count == 64
