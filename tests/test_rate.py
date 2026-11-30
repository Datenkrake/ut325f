"""The link: the rate, the age and the timestamps of the frames.

The meter sends its frames in bursts - they pile up in the buffer of the
USB link and arrive together.  Two things follow from that:

- the frame rate has to be counted over a window, not derived from the
  age of the last frame,
- every frame has to carry the time it *arrived*, not the time the app
  got around to it - otherwise a whole burst lands on one point of the
  graph.
"""

import asyncio

from ut325f.link.simulator import SimulatorLink


def test_the_rate_is_counted_over_a_window():
    async def run():
        link = SimulatorLink(interval=0.02)
        await link.open()
        try:
            await asyncio.sleep(0.5)
            return link.rate()
        finally:
            await link.close()

    rate = asyncio.run(run())
    assert rate is not None
    # The simulator sends a frame every 20 ms.
    assert 20 < rate < 80


def test_the_rate_is_none_without_frames():
    async def run():
        link = SimulatorLink(interval=0.02)
        await link.open()
        try:
            return link.rate()
        finally:
            await link.close()

    assert asyncio.run(run()) is None


def test_the_age_is_the_time_since_the_last_frame():
    async def run():
        link = SimulatorLink(interval=0.05)
        await link.open()
        try:
            await asyncio.sleep(0.2)
            first = link.age()
            # The link has to keep running while the time passes.
            await asyncio.sleep(0.15)
            return first, link.age()
        finally:
            await link.close()

    first, second = asyncio.run(run())
    assert first is not None and second is not None
    # The age is the time since the last frame, so it stays small while the
    # frames keep coming.
    assert second < 0.5


def test_every_frame_carries_the_time_it_arrived():
    """A burst of frames must not land on one point of the graph."""
    async def run():
        link = SimulatorLink(interval=0.02)
        await link.open()
        try:
            stamps = []
            async for _raw, received_at in link.frames():
                stamps.append(received_at)
                if len(stamps) >= 5:
                    break
            return stamps
        finally:
            await link.close()

    stamps = asyncio.run(run())
    assert len(stamps) == 5
    # The times go up, and they are not all the same.
    assert stamps == sorted(stamps)
    assert len(set(stamps)) > 1


def test_the_frames_of_a_burst_keep_their_own_times():
    """The frames that arrive together still have their own times."""
    from ut325f.link.base import Frame

    frames = []
    base = 1000.0
    for index in range(3):
        frames.append(Frame(b"\xaa\x55\x00\x03\x01\x00\x00", base + index))
    assert [f.received_at for f in frames] == [base, base + 1, base + 2]


def test_the_rate_counts_only_the_measurement_frames():
    """The answers to the commands are not part of the stream of readings."""
    import time

    from ut325f import protocol as proto
    from ut325f.link.base import Link

    link = Link()
    measurement = proto.build_frame(bytes([proto.RESP_MEASUREMENT]) + bytes(49))
    answer = proto.build_frame(bytes([proto.RESP_DEVICE_INFO]) + bytes(22))

    # Three measurement frames, one per second.
    for _ in range(3):
        link.push_frame(measurement)
        time.sleep(1.0)
    # Ten answers in a row - they must not make the rate explode.
    for _ in range(10):
        link.push_frame(answer)

    rate = link.rate()
    assert rate is not None
    assert 0.5 < rate < 2.0


def test_a_burst_gets_the_times_the_meter_made_the_samples():
    """A burst of frames must not land on one point of the graph.

    The meter measures every interval seconds and sends the frames in
    packets.  The frames of a burst were therefore produced one interval
    apart, ending with the frame that arrived now.
    """
    from ut325f import protocol as proto
    from ut325f.link.base import Link

    link = Link()
    link.interval = 1.0
    measurement = proto.build_frame(bytes([proto.RESP_MEASUREMENT]) + bytes(49))

    # Three frames that arrive together.
    link.push_frames([measurement, measurement, measurement])

    stamps = [stamp for stamp, _raw in link._recent(3)]
    assert len(stamps) == 3
    # One interval apart.
    assert stamps[1] - stamps[0] == pytest_approx(1.0)
    assert stamps[2] - stamps[1] == pytest_approx(1.0)


def pytest_approx(value):
    import pytest

    return pytest.approx(value, abs=0.01)


def test_a_stale_link_is_not_reopened():
    """A quiet port is not a broken port - reopening it does not help."""
    from ut325f.link.serial_link import SerialLink

    assert SerialLink.reopen_on_stale is False


def test_the_bluetooth_link_is_reopened_when_it_goes_stale():
    """A Bluetooth link can really die, so it is opened again."""
    from ut325f.link.ble_link import BleLink

    assert BleLink.reopen_on_stale is True
