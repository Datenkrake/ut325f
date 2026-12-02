"""The device layer: every command against the fake meter."""

import asyncio

import pytest

from ut325f import protocol as proto
from ut325f import settings as settings_module
from ut325f.device import Device, DeviceTimeout
from ut325f.link.simulator import SimulatorLink, SyntheticMeter


def run(coro):
    return asyncio.run(coro)


async def make_device(meter=None):
    link = SimulatorLink(meter=meter if meter is not None else SyntheticMeter(),
                         period=0.02)
    device = Device(link, timeout=2.0)
    await device.start()
    return device


def test_device_info():
    async def go():
        device = await make_device()
        try:
            return await device.device_info()
        finally:
            await device.stop()

    info = run(go())
    assert info["name"] == "UT325F SIM"
    assert info["firmware_major"] == 1
    assert info["firmware_minor"] == 5


def test_read_settings():
    async def go():
        device = await make_device()
        try:
            return await device.read_settings()
        finally:
            await device.stop()

    settings = run(go())
    assert settings.interval == 1
    assert settings.unit == 0
    assert settings.hold == 0


def test_the_settings_payload_is_decoded():
    payload = bytes([proto.RESP_SETTING]) + bytes([
        0x00,  # 1 unused
        0x01,  # 2 hold
        0x01,  # 3 bluetooth
        0x01,  # 4 auto power off
        0x00, 0x00, 0x00, 0x00,  # 5..8 unused
        0x05,  # 9 interval
        0x02,  # 10 measure mode
        0x01,  # 11 unit (F)
        0x03,  # 12 difference mode
        0x01,  # 13 mains frequency
        0x00, 0x00, 0x00,  # 14..16 unused
    ])
    settings = settings_module.Settings.decode(payload)
    assert settings.hold == 1
    assert settings.bluetooth == 1
    assert settings.auto_power_off == 1
    assert settings.interval == 5
    assert settings.measure_mode == 2
    assert settings.unit == 1
    assert settings.difference_mode == 3
    assert settings.mains_frequency == 1


def test_write_a_setting_and_read_it_back():
    async def go():
        meter = SyntheticMeter()
        device = await make_device(meter)
        try:
            updated, problems = await device.write_settings({"interval": 3})
            assert problems == []
            return updated, meter.settings
        finally:
            await device.stop()

    updated, meter_settings = run(go())
    assert updated.interval == 3
    assert meter_settings["interval"] == 3


def test_several_settings_are_written_with_one_read_back():
    """Every write goes out and the settings are read back once."""
    class CountingMeter(SyntheticMeter):
        """A meter that counts the settings reads."""

        def __init__(self):
            super().__init__()
            self.reads = 0

        def handle(self, payload):
            if payload[0] == proto.CMD_READ_SETTING:
                self.reads += 1
            return super().handle(payload)

    async def go():
        meter = CountingMeter()
        device = await make_device(meter)
        try:
            updated, problems = await device.write_settings(
                {"interval": 4, "unit": "F", "hold": True})
            return updated, problems, meter
        finally:
            await device.stop()

    updated, problems, meter = run(go())
    assert problems == []
    assert updated.interval == 4
    assert updated.unit == 1
    assert updated.hold == 1
    assert meter.settings["interval"] == 4
    assert meter.settings["unit"] == 1
    assert meter.settings["hold"] == 1
    # One read for the whole batch.
    assert meter.reads == 1


def test_a_write_that_does_not_take_is_reported():
    """A field that does not take is reported - and the others still go out."""

    class Stubborn(SyntheticMeter):
        def apply_setting(self, field, value):
            pass  # the meter ignores the write

    async def go():
        meter = Stubborn()
        device = await make_device(meter)
        try:
            return await device.write_settings({"interval": 9, "unit": "F"}), meter
        finally:
            await device.stop()

    (updated, problems), meter = run(go())
    assert updated is not None
    assert len(problems) == 2
    assert all("interval" in problem or "unit" in problem for problem in problems)


def test_a_meter_that_does_not_answer_reports_the_write():
    """A silent meter must not raise - the writes went out anyway."""

    class Silent(SyntheticMeter):
        def handle(self, payload):
            return []

    async def go():
        device = await make_device(Silent())
        try:
            return await device.write_settings({"interval": 9}, timeout=0.2)
        finally:
            await device.stop()

    updated, problems = run(go())
    assert updated is None
    assert problems
    assert "0x35" in problems[0]


def test_write_the_unit():
    async def go():
        meter = SyntheticMeter()
        device = await make_device(meter)
        try:
            updated, _problems = await device.write_settings({"unit": "F"})
            return updated, meter.settings
        finally:
            await device.stop()

    updated, meter_settings = run(go())
    assert updated.unit == 1
    assert meter_settings["unit"] == 1


def test_a_value_the_meter_must_not_get_is_refused_before_anything_is_sent():
    async def go():
        meter = SyntheticMeter()
        device = await make_device(meter)
        try:
            with pytest.raises(ValueError):
                await device.write_settings({"unit": "F", "interval": 0})
            return meter.settings
        finally:
            await device.stop()

    assert run(go())["unit"] == 0


def test_the_recording_can_be_started_and_stopped():
    async def go():
        meter = SyntheticMeter()
        device = await make_device(meter)
        try:
            await device.start_recording()
            started = device.recording
            await device.stop_recording()
            return started, device.recording, meter.recording
        finally:
            await device.stop()

    started, stopped, meter_state = run(go())
    assert started is True
    assert stopped is False
    assert meter_state is False


def test_the_record_count():
    async def go():
        device = await make_device(SyntheticMeter(records=100))
        try:
            return await device.record_count()
        finally:
            await device.stop()

    assert run(go()) == 100


def test_the_clock_is_set():
    async def go():
        meter = SyntheticMeter()
        device = await make_device(meter)
        try:
            await device.set_clock()
            return meter.settings
        finally:
            await device.stop()

    run(go())


def test_a_command_that_is_not_answered_times_out():
    class Silent(SyntheticMeter):
        def handle(self, payload):
            return []

    async def go():
        device = await make_device(Silent())
        try:
            with pytest.raises(DeviceTimeout):
                await device.device_info()
        finally:
            await device.stop()

    run(go())


def test_the_live_frames_become_samples():
    async def go():
        samples = []
        three = asyncio.Event()

        def on_sample(sample):
            samples.append(sample)
            if len(samples) >= 3:
                three.set()

        device = Device(SimulatorLink(meter=SyntheticMeter(), period=0.02),
                        timeout=2.0, on_sample=on_sample)
        await device.start()
        try:
            await asyncio.wait_for(three.wait(), timeout=5)
        finally:
            await device.stop()
        return samples[:3]

    samples = run(go())
    assert len(samples) == 3
    for sample in samples:
        assert len(sample.ch) == 4
        assert len(sample.probe) == 4
        assert sample.unit == "C"


def test_the_records_are_downloaded():
    async def go():
        device = await make_device(SyntheticMeter(records=64))
        try:
            from ut325f.records import RecordDownload

            download = RecordDownload(device)
            records = await download.run()
            return records, download
        finally:
            await device.stop()

    records, download = run(go())
    assert download.blocks_total == 2
    assert len(records) == 64
    assert all(r["checksum_ok"] for r in records)


def test_a_block_that_the_link_lost_is_asked_for_again():
    """The USB link loses bytes in the bursts - a block can be missing."""
    from ut325f import protocol as proto

    class LossyMeter(SyntheticMeter):
        """A meter whose first block never survives the checksum."""

        def __init__(self, records=64):
            super().__init__(records=records)
            self.lost = False

        def handle(self, payload):
            frames = super().handle(payload)
            if payload[0] == proto.CMD_READ_RECORDS and not self.lost:
                self.lost = True
                # The first block is dropped on the way to the host.
                frames = [f for f in frames
                          if proto.frame_body(f)[0] != proto.RESP_RECORD_BLOCK]
            return frames

    async def go():
        meter = LossyMeter()
        device = await make_device(meter)
        try:
            from ut325f.records import RecordDownload

            download = RecordDownload(device)
            records = await download.run()
            return records, download
        finally:
            await device.stop()

    records, download = run(go())
    assert len(records) == 64
    assert download.blocks_done == 2
    # The block was asked for again.
    assert [r["block"] for r in records] == [0] * 32 + [1] * 32


def test_a_meter_that_loses_multi_block_bursts_is_still_read():
    """The download asks for one block at a time.

    A block frame is 1033 bytes and the USB link loses bytes when it has
    to carry a lot of them at once.  A meter whose multi-block answers do
    not survive the link must still be read completely.
    """
    from ut325f import protocol as proto

    class BurstLossyMeter(SyntheticMeter):
        """A meter whose multi-block answers do not survive the link."""

        def __init__(self, records=64):
            super().__init__(records=records)
            self.commands = []

        def handle(self, payload):
            if payload[0] != proto.CMD_READ_RECORDS:
                return super().handle(payload)
            self.commands.append(payload)
            count = proto.struct.unpack_from(">H", payload, 3)[0]
            if count == 1:
                return super().handle(payload)
            # A burst of several blocks does not survive: the answer is
            # mangled on the way to the host, so the frame is dropped.
            return [bytes([proto.RESP_RECORD_BLOCK]) + bytes(100)]

    async def go():
        meter = BurstLossyMeter()
        device = await make_device(meter)
        try:
            from ut325f.records import RecordDownload

            download = RecordDownload(device)
            records = await download.run()
            return records, download, meter
        finally:
            await device.stop()

    records, download, meter = run(go())
    # Every command asked for a single block.
    assert meter.commands
    for command in meter.commands:
        assert proto.struct.unpack_from(">H", command, 3)[0] == 1
    # The download still holds every record.
    assert len(records) == 64
    assert download.blocks_done == 2
    assert all(r["checksum_ok"] for r in records)


def test_a_meter_that_answers_no_download_at_all_is_reported():
    """A meter that ignores the download command is an error, not an empty file."""
    from ut325f import protocol as proto

    class SilentMeter(SyntheticMeter):
        """A meter that never answers the download command."""

        def handle(self, payload):
            if payload[0] == proto.CMD_READ_RECORDS:
                return []
            return super().handle(payload)

    async def go():
        meter = SilentMeter()
        device = await make_device(meter)
        try:
            from ut325f.records import RecordDownload

            download = RecordDownload(device, timeout=0.2, retries=2,
                                      retry_pause=0.0)
            records = await download.run()
            return records, download
        finally:
            await device.stop()

    records, download = run(go())
    assert records == []
    assert download.error
    assert "0x32" in download.error


def test_the_records_past_the_count_are_dropped():
    """The meter fills the last block up to its full size.

    The records past the count are padding without a valid checksum, so
    the download must not keep them.
    """
    from ut325f import protocol as proto

    class PaddedMeter(SyntheticMeter):
        """A meter with 39 records, so the last block is padded."""

        def __init__(self):
            super().__init__(records=39)

        def handle(self, payload):
            if payload[0] != proto.CMD_READ_RECORDS:
                return super().handle(payload)
            out = []
            for body in super().handle(payload):
                if body[0] != proto.RESP_RECORD_BLOCK:
                    out.append(body)
                    continue
                index = proto.struct.unpack_from(">H", body, 1)[0]
                chunk = body[3:]
                if index == 1:
                    # The meter pads the last block with 0xff.
                    chunk = (chunk[:7 * proto.RECORD_SIZE]
                             + b"\xff" * (25 * proto.RECORD_SIZE))
                out.append(bytes([proto.RESP_RECORD_BLOCK])
                           + proto.struct.pack(">H", index) + chunk)
            return out

    async def go():
        meter = PaddedMeter()
        device = await make_device(meter)
        try:
            from ut325f.records import RecordDownload

            download = RecordDownload(device)
            records = await download.run()
            return records, download
        finally:
            await device.stop()

    records, download = run(go())
    # Only the 39 records the meter reported.
    assert len(records) == 39
    assert all(r["checksum_ok"] for r in records)
    assert [r["index"] for r in records] == list(range(39))


def test_a_slow_transfer_does_not_time_out():
    """The timeout is for the next frame, not for the whole transfer.

    The link delivers the record blocks in bursts, so a transfer of many
    blocks takes longer than the time to wait for one frame.  Every frame
    that arrives gives the next one the full time again.
    """
    from ut325f.link.simulator import SimulatorLink

    class SlowLink(SimulatorLink):
        """A link whose answers arrive one after the other."""

        async def _write(self, frame):
            body = proto.frame_body(frame)
            payloads = self.meter.handle(body)

            async def deliver():
                for payload in payloads:
                    await asyncio.sleep(0.1)
                    self.push_frame(proto.build_frame(payload))

            # The frames arrive after the command was written, so the
            # transfer really has to wait for them.
            asyncio.get_running_loop().create_task(deliver())

    async def go():
        link = SlowLink(SyntheticMeter(records=256))
        device = Device(link, timeout=0.5)
        await device.start()
        try:
            payload = proto.cmd_read_records_payload(0, 8)
            frames = []
            try:
                async for frame in device.transfer(
                        payload, (proto.RESP_RECORD_BLOCK,), timeout=0.5):
                    frames.append(frame)
            except DeviceTimeout:
                # The transfer ends when no further block comes.
                pass
            return frames
        finally:
            await device.stop()

    frames = run(go())
    # Eight blocks, one every 0.1 s: the whole transfer takes 0.8 s, which
    # is more than the 0.5 s a frame may take.
    assert len(frames) == 8


def test_the_erase_clears_the_records():
    async def go():
        meter = SyntheticMeter(records=64)
        device = await make_device(meter)
        try:
            await device.erase_records()
            return await device.record_count()
        finally:
            await device.stop()

    assert run(go()) == 0


def test_the_reset_restores_the_factory_settings():
    async def go():
        meter = SyntheticMeter()
        meter.settings["hold"] = 1
        meter.settings["unit"] = 1
        device = await make_device(meter)
        try:
            await device.reset_settings()
            return meter.settings
        finally:
            await device.stop()

    meter_settings = run(go())
    assert meter_settings["hold"] == 0
    assert meter_settings["bluetooth"] == 0
    assert meter_settings["unit"] == 0


def test_the_known_state_sequence():
    from ut325f.recovery import reset_to_known_state

    async def go():
        meter = SyntheticMeter()
        meter.settings["hold"] = 1
        meter.settings["unit"] = 1
        device = await make_device(meter)
        try:
            result = await reset_to_known_state(device)
            return result, meter
        finally:
            await device.stop()

    result, meter = run(go())
    assert result.before.hold == 1
    assert result.final.hold == 0
    assert result.final.interval == 1
    assert result.final.bluetooth == 1
    assert meter.recording is True
    assert "reset the settings" in result.steps


@pytest.mark.parametrize("indices, size, chunks", [
    (range(5), 1, [(0, 1), (1, 1), (2, 1), (3, 1), (4, 1)]),
    (range(5), 2, [(0, 2), (2, 2), (4, 1)]),
    ([3, 7, 8, 9], 4, [(3, 1), (7, 3)]),
    ([9, 3, 4], 8, [(3, 2), (9, 1)]),
])
def test_the_blocks_are_asked_for_in_runs_without_gaps(indices, size, chunks):
    from ut325f.records import _chunks

    assert _chunks(indices, size) == chunks


def test_a_failing_sample_consumer_does_not_stop_the_frames():
    async def go():
        calls = []

        def on_sample(sample):
            calls.append(sample)
            raise RuntimeError("a consumer bug")

        device = Device(SimulatorLink(meter=SyntheticMeter(), period=0.02),
                        timeout=2.0, on_sample=on_sample)
        await device.start()
        try:
            await asyncio.sleep(0.3)
            # The commands still get their answers too.
            info = await device.device_info()
        finally:
            await device.stop()
        return len(calls), info

    calls, info = run(go())
    assert calls > 3
    assert info["name"] == "UT325F SIM"
