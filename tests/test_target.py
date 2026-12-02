"""The target state: the meter is put into the state the app needs.

The target state is what the app *writes*: the interval of one second, the
unit degrees Celsius, HOLD off, the auto power off off and the device
recording running.  A meter that does not answer gets the writes anyway and
the app says that its settings are unknown.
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


async def make_device(meter, timeout=2.0):
    link = SimulatorLink(meter=meter, interval=0.02)
    device = Device(link, timeout=timeout)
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
    """The recording comes after the writes and their read back."""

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
    assert commands[-1] == proto.CMD_RECORDING
    assert commands[-2] == proto.CMD_READ_SETTING
    # The clock comes first.
    assert commands[0] == proto.CMD_SET_RTC


def test_the_app_knows_that_the_recording_runs():
    """The target state starts the recording - the UI has to show it."""
    async def go():
        meter = SyntheticMeter()
        device = await make_device(meter)
        try:
            await apply_target_state(device)
            return device.recording
        finally:
            await device.stop()

    assert run(go()) is True


def test_a_meter_that_does_not_answer_still_gets_the_writes():
    async def go():
        meter = SilentMeter()
        sent = recorder(meter)
        device = await make_device(meter, timeout=0.2)
        try:
            return await apply_target_state(device), sent
        finally:
            await device.stop()

    report, sent = run(go())
    commands = [payload[0] for payload in sent]
    assert proto.CMD_SET_SETTING in commands
    assert proto.CMD_RECORDING in commands
    assert proto.CMD_SET_RTC in commands
    assert report.answered is False
    assert report.ok is False
    assert not any(step.verified for step in report.steps)


def test_the_report_lists_the_steps_and_the_errors():
    async def go():
        meter = SilentMeter()
        device = await make_device(meter, timeout=0.2)
        try:
            return await apply_target_state(device)
        finally:
            await device.stop()

    report = run(go())
    names = [step.name for step in report.steps]
    assert "read the settings" in names
    assert "start the recording" in names
    assert report.errors
    assert report.answered is False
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
        device = await make_device(meter, timeout=0.2)
        try:
            return await apply_target_state(device)
        finally:
            await device.stop()

    report = run(go())
    assert report.answered is True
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


def wait_for(predicate, tries=60):
    """Poll ``predicate`` in the event loop for up to ``tries`` × 0.1 s."""
    async def go():
        for _ in range(tries):
            if predicate():
                return True
            await asyncio.sleep(0.1)
        return predicate()
    return go()


def test_a_meter_that_does_not_answer_leaves_its_settings_unknown(tmp_path):
    """The connect still works and the samples still come in."""
    config = make_config(tmp_path, command_timeout=0.2)

    async def go():
        runtime = SilentRuntime(config)
        try:
            await runtime.start()
            await wait_for(lambda: runtime.snapshot()["device"]["target"]
                           and len(runtime.history) > 0)
            return runtime.snapshot(), runtime.history.series()
        finally:
            await runtime.stop()

    snapshot, samples = run(go())
    assert snapshot["device"]["target"]["answered"] is False
    # A stale value would be a lie.
    assert snapshot["device"]["settings"] is None
    assert len(samples["ch1"]) > 0


def test_the_target_state_is_applied_again_when_the_link_comes_back(tmp_path):
    from ut325f.link.base import LinkState

    config = make_config(tmp_path, command_timeout=0.2)
    meter = SyntheticMeter()
    original = SyntheticMeter.handle.__get__(meter)
    state = {"answering": False}
    meter.handle = lambda payload: original(payload) if state["answering"] else []

    async def go():
        runtime = SilentRuntime(config, meter=meter)
        try:
            await runtime.start()
            assert await wait_for(lambda: runtime.snapshot()["device"]["target"])
            assert runtime.snapshot()["device"]["target"]["ok"] is False
            # The meter is switched on again: the link goes quiet and comes back.
            state["answering"] = True
            runtime.link.set_state(LinkState.STALE)
            runtime.link.set_state(LinkState.CONNECTED)
            await wait_for(lambda: runtime.snapshot()["device"]["target"]["ok"])
            return runtime.snapshot()
        finally:
            await runtime.stop()

    snapshot = run(go())
    assert snapshot["device"]["target"]["ok"] is True
    assert snapshot["device"]["settings"]["interval"] == 1
