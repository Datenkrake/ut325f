"""The device layer: every command against the fake meter."""

import asyncio

import pytest

from ut325f import protocol as proto
from ut325f import settings as settings_module
from ut325f.device import Device, DeviceError, DeviceTimeout
from ut325f.link.simulator import SimulatorLink, SyntheticMeter


def run(coro):
    return asyncio.run(coro)


async def make_device(meter=None):
    link = SimulatorLink(meter=meter if meter is not None else SyntheticMeter(),
                         interval=0.02)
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
            await device.read_settings()
            updated = await device.set_interval(3)
            return updated, meter.settings
        finally:
            await device.stop()

    updated, meter_settings = run(go())
    assert updated.interval == 3
    assert meter_settings["interval"] == 3


def test_write_the_unit():
    async def go():
        meter = SyntheticMeter()
        device = await make_device(meter)
        try:
            await device.read_settings()
            updated = await device.set_unit("F")
            return updated, meter.settings
        finally:
            await device.stop()

    updated, meter_settings = run(go())
    assert updated.unit == 1
    assert meter_settings["unit"] == 1


def test_a_write_that_does_not_take_effect_is_an_error():
    """A read back that does not match must be reported, not ignored."""

    class Stubborn(SyntheticMeter):
        def _apply_setting(self, setting_id, block):
            pass  # the meter ignores the write

    async def go():
        device = await make_device(Stubborn())
        try:
            await device.read_settings()
            with pytest.raises(DeviceError):
                await device.set_interval(9)
        finally:
            await device.stop()

    run(go())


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
        device = await make_device()
        samples = []

        async def collect():
            async for sample in device.samples():
                samples.append(sample)
                if len(samples) >= 3:
                    break

        try:
            await asyncio.wait_for(collect(), timeout=5)
        finally:
            await device.stop()
        return samples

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
