"""The reset to the known state has to work on a meter that does not answer.

That is the whole point of it: the meter is in a state where it pushes no
frames and does not answer the commands, and the reset is what brings it
back.  So the writes have to go out even when the reads time out.
"""

import asyncio

import pytest

from ut325f import protocol as proto
from ut325f.device import Device
from ut325f.link.simulator import SimulatorLink, SyntheticMeter
from ut325f.recovery import RecoveryError, reset_to_known_state


class SilentMeter(SyntheticMeter):
    """A meter that answers nothing - the state the reset is meant to fix."""

    def handle(self, payload):
        return []


def run(coro):
    return asyncio.run(coro)


async def make_device(meter):
    link = SimulatorLink(meter=meter, interval=0.05)
    device = Device(link, timeout=0.5)
    await device.start()
    return device


def test_the_reset_is_sent_even_when_the_meter_does_not_answer():
    """The writes must go out even when every read fails."""
    meter = SilentMeter()
    sent = []
    original = meter.handle

    def record(payload):
        sent.append(payload)
        return original(payload)

    meter.handle = record

    async def go():
        device = await make_device(meter)
        try:
            with pytest.raises(RecoveryError):
                await reset_to_known_state(device)
        finally:
            await device.stop()

    run(go())

    commands = [payload[0] for payload in sent]
    # The reset itself must have been sent.
    assert proto.CMD_RESET_SETTINGS in commands
    # And so must the interval, the Bluetooth and the recording.
    assert proto.CMD_SET_SETTING in commands
    assert proto.CMD_RECORDING in commands
    # The clock.
    assert proto.CMD_SET_RTC in commands


def test_the_reset_reports_the_steps_that_failed():
    async def go():
        device = await make_device(SilentMeter())
        try:
            with pytest.raises(RecoveryError) as info:
                await reset_to_known_state(device)
            return str(info.value)
        finally:
            await device.stop()

    message = run(go())
    assert "does not answer" in message


def test_the_reset_works_on_a_meter_that_answers():
    async def go():
        meter = SyntheticMeter()
        meter.settings["hold"] = 1
        device = await make_device(meter)
        try:
            return await reset_to_known_state(device), meter
        finally:
            await device.stop()

    result, meter = run(go())
    assert result.errors == []
    assert result.final.hold == 0
    assert result.final.interval == 1
    assert result.final.bluetooth == 1
    assert meter.recording is True


def test_the_auto_power_off_is_turned_off_again():
    """The factory reset turns the auto power off on.

    With it on the meter switches itself off after ten minutes, and with
    the meter off the USB link stops passing data - so the reset has to
    turn it off again.
    """
    async def go():
        meter = SyntheticMeter()
        device = await make_device(meter)
        try:
            return await reset_to_known_state(device), meter
        finally:
            await device.stop()

    result, meter = run(go())
    # The factory default of the meter has the auto power off on.
    assert meter.settings["auto_power_off"] == 0
    assert result.final.auto_power_off == 0


def test_the_reads_are_tolerated_but_reported():
    """A meter that answers the reads but not the settings still gets reset."""
    class HalfSilent(SyntheticMeter):
        def handle(self, payload):
            if payload[0] == proto.CMD_READ_SETTING:
                return []
            return super().handle(payload)

    async def go():
        meter = HalfSilent()
        device = await make_device(meter)
        try:
            with pytest.raises(RecoveryError):
                await reset_to_known_state(device)
            return meter
        finally:
            await device.stop()

    meter = run(go())
    # The reset went out even though the settings could not be read.
    assert meter.settings["hold"] == 0
    assert meter.settings["interval"] == 1
