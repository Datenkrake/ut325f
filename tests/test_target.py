"""The target state: the meter is put into the state the app needs.

The target state is what the app *writes*: the interval of one second, the
unit degrees Celsius, HOLD off and the device recording running.  It has to
work on a meter that does not answer - the writes go out anyway and the app
says that the state of the meter is unknown.
"""

import asyncio

import pytest

from ut325f import protocol as proto
from ut325f import settings as settings_module
from ut325f.app.config import load as load_config
from ut325f.app.server import Runtime
from ut325f.device import Device
from ut325f.link.simulator import SimulatorLink, SyntheticMeter
from ut325f.target import apply_target_state


class SilentMeter(SyntheticMeter):
    """A meter that answers nothing."""

    def handle(self, payload):
        return []


def run(coro):
    return asyncio.run(coro)


async def make_device(meter):
    link = SimulatorLink(meter=meter, interval=0.02)
    device = Device(link, timeout=2.0)
    await device.start()
    return device


def recorder(meter):
    """A meter that remembers the commands it was sent."""
    sent = []
    original = meter.handle

    def handle(payload):
        sent.append(bytes(payload))
        return original(payload)

    meter.handle = handle
    return sent


def test_the_target_state_lands_in_the_meter():
    async def go():
        meter = SyntheticMeter()
        meter.settings["hold"] = 1
        meter.settings["unit"] = 1        # °F
        meter.settings["interval"] = 5
        meter.settings["auto_power_off"] = 1
        sent = recorder(meter)
        device = await make_device(meter)
        try:
            return await apply_target_state(device), meter, sent
        finally:
            await device.stop()

    report, meter, sent = run(go())
    assert report.ok, report.errors
    assert report.errors == []
    assert meter.settings["hold"] == 0
    assert meter.settings["unit"] == 0
    assert meter.settings["interval"] == 1
    # The meter must not switch itself off - with it off, the USB link
    # stops passing data.
    assert meter.settings["auto_power_off"] == 0
    assert meter.recording is True


def test_the_recording_is_started_last():
    """A meter that ignores the commands while it records would swallow
    every step before it - so the recording comes after the writes."""

    async def go():
        meter = SyntheticMeter()
        sent = recorder(meter)
        device = await make_device(meter)
        try:
            await apply_target_state(device)
            return sent
        finally:
            await device.stop()

    sent = run(go())
    commands = [payload[0] for payload in sent]
    assert proto.CMD_RECORDING in commands
    # No write comes after the recording - only the read that verifies it.
    assert commands.index(proto.CMD_RECORDING) > max(
        index for index, command in enumerate(commands)
        if command == proto.CMD_SET_SETTING)
    assert commands[-1] == proto.CMD_READ_SETTING
    # The clock comes first.
    assert commands[0] == proto.CMD_SET_RTC


def test_the_app_knows_that_the_recording_runs():
    """The target state starts the recording - the UI has to show it.

    The flag of the device is what the UI reads, so it has to be set when
    the recording is started as part of the batch.
    """
    async def go():
        meter = SyntheticMeter()
        device = await make_device(meter)
        try:
            await apply_target_state(device)
            return device.recording
        finally:
            await device.stop()

    assert run(go()) is True


def test_the_blind_path_sends_the_writes_without_a_read_back():
    """A meter that does not answer still gets the writes."""

    async def go():
        meter = SilentMeter()
        sent = recorder(meter)
        device = await make_device(meter)
        try:
            return await apply_target_state(device, verify=False), sent
        finally:
            await device.stop()

    report, sent = run(go())
    commands = [payload[0] for payload in sent]
    assert proto.CMD_SET_SETTING in commands
    assert proto.CMD_RECORDING in commands
    assert proto.CMD_SET_RTC in commands
    # The steps went out, but nothing was verified.
    assert report.degraded is True
    assert report.ok is False
    assert all(step.ok for step in report.steps)
    assert not any(step.verified for step in report.steps)


def test_the_report_lists_the_steps_and_the_errors():
    async def go():
        meter = SilentMeter()
        device = await make_device(meter)
        try:
            return await apply_target_state(device, timeout=0.2)
        finally:
            await device.stop()

    report = run(go())
    names = [step.name for step in report.steps]
    assert "read the settings" in names
    assert "start the recording" in names
    assert report.errors
    assert report.degraded is True
    assert report.ok is False


def test_a_meter_that_answers_the_reads_but_not_the_writes_is_reported():
    class HalfSilent(SyntheticMeter):
        def handle(self, payload):
            if payload[0] == proto.CMD_SET_SETTING:
                return []
            return super().handle(payload)

    async def go():
        meter = HalfSilent()
        meter.settings["hold"] = 1
        meter.settings["unit"] = 1
        meter.settings["interval"] = 5
        device = await make_device(meter)
        try:
            return await apply_target_state(device, timeout=0.2)
        finally:
            await device.stop()

    report = run(go())
    assert report.degraded is False
    assert report.ok is False
    assert any("hold" in error.lower() for error in report.errors)
    assert any("interval" in error.lower() for error in report.errors)


# -- the app -------------------------------------------------------------


class SilentRuntime(Runtime):
    """A runtime whose meter answers nothing."""

    def __init__(self, config, meter=None):
        super().__init__(config)
        self.meter = meter if meter is not None else SilentMeter()

    def make_link(self, transport, address=None):
        return SimulatorLink(meter=self.meter, on_frame=self._on_frame)


def make_config(tmp_path, **link):
    config = load_config(path=str(tmp_path / "config.toml"), env={}, overrides={
        "transport": "simulator",
        "data_dir": str(tmp_path / "data"),
    })
    for name, value in link.items():
        config.set("link", name, value)
    return config


def test_a_meter_that_does_not_answer_degrades_the_app(tmp_path):
    """The connect still works, the samples still come in."""
    config = make_config(tmp_path, retry_seconds=0.1, command_timeout=0.2)

    async def go():
        runtime = SilentRuntime(config)
        try:
            await runtime.start()
            # The state of the meter is read in the background, and the
            # samples come in at the rate of the meter.
            for _ in range(60):
                await asyncio.sleep(0.1)
                if (runtime.snapshot()["device"]["degraded"]
                        and len(runtime.history) > 0):
                    break
            snapshot = runtime.snapshot()
            samples = runtime.history.series()
            return snapshot, samples
        finally:
            await runtime.stop()

    snapshot, samples = run(go())
    assert snapshot["device"]["degraded"] is True
    assert snapshot["device"]["degraded_reason"]
    # The settings are unknown - a stale value would be a lie.
    assert snapshot["device"]["settings"] is None
    # The cyclic read keeps running.
    assert len(samples["ch1"]) > 0


def test_the_retry_stops_when_the_meter_answers(tmp_path):
    config = make_config(tmp_path, retry_seconds=0.1, command_timeout=0.2)
    meter = SyntheticMeter()
    original = SyntheticMeter.handle.__get__(meter)
    state = {"answering": False}

    def handle(payload):
        if state["answering"]:
            return original(payload)
        return []

    meter.handle = handle

    async def go():
        runtime = SilentRuntime(config, meter=meter)
        try:
            await runtime.start()
            # The state of the meter is read in the background.
            for _ in range(50):
                await asyncio.sleep(0.1)
                if runtime.snapshot()["device"]["degraded"]:
                    break
            assert runtime.snapshot()["device"]["degraded"] is True
            # The meter comes back.
            state["answering"] = True
            for _ in range(50):
                await asyncio.sleep(0.1)
                if not runtime.snapshot()["device"]["degraded"]:
                    break
            snapshot = runtime.snapshot()
            return snapshot, runtime
        finally:
            await runtime.stop()

    snapshot, _runtime = run(go())
    assert snapshot["device"]["degraded"] is False
    assert snapshot["device"]["target"]["ok"] is True
    assert snapshot["device"]["settings"]["interval"] == 1


def test_the_settings_of_the_hardware_are_decoded():
    """The answer of 0x35 that the hardware gave on 2026-11-30."""
    payload = bytes.fromhex("0601000001000000000100000000050101")
    settings = settings_module.Settings.decode(payload)
    assert settings.hold == 0
    assert settings.bluetooth == 0
    assert settings.auto_power_off == 1
    assert settings.interval == 1
    assert settings.measure_mode == 0
    assert settings_module.MEASURE_MODES[settings.measure_mode] == "max"
    assert settings.unit == 0
    assert settings_module.unit_name(settings.unit) == "C"
    assert settings.difference_mode == 0
    assert settings.mains_frequency == 0


def test_the_auto_power_off_can_be_written():
    """Its id is the bit of the third byte of the value block.

    With the auto power off on, the meter switches itself off after a
    while - and with the meter off, the USB link stops passing data.
    """
    assert settings_module.SETTING_IDS["auto_power_off"] == 0x0008
    assert "auto_power_off" not in settings_module.READ_ONLY_FIELDS
    payload = settings_module.Settings().payload_for("auto_power_off", 0)
    assert payload.hex(" ") == ("43 00 08 00 00 00 00 00 00 00 00 00 "
                                "00 00 00 00")
    block = settings_module.Settings().block_for("auto_power_off", 1)
    assert block[3] == 1


def test_the_unit_write_is_the_one_from_the_protocol():
    """The 0x43 write of the unit, byte for byte.

    The unit is at block[10], so the answer byte 11 carries it back.
    """
    payload = settings_module.Settings().payload_for("unit", 0)
    assert payload.hex(" ") == ("43 00 80 00 00 00 00 00 00 00 00 00 "
                                "00 00 00 00")
    payload = settings_module.Settings().payload_for("unit", 1)
    assert payload.hex(" ") == ("43 00 80 00 00 00 00 00 00 00 00 00 "
                                "00 01 00 00")


@pytest.mark.parametrize("value", [1, 2, 60, 255])
def test_the_interval_write_is_the_same_for_both_layouts(value):
    """A value below 256 gives the same block, whether the meter reads a
    uint32 at block[5:9] or a single byte at block[8]."""
    block = settings_module.Settings().block_for("interval", value)
    assert len(block) == 13
    assert block[8] == value
    assert block[5:9] == value.to_bytes(4, "big")
