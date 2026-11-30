"""Bringing the meter back into a known state.

The meter can end up showing a clock badge and a difference mode instead of
live readings, and stop pushing measurement frames.  The vendor's own app
recovers from that with a settings reset that keeps the stored records.

Several settings (HOLD, the difference mode, the measure mode, the unit and
the mains frequency) have no confirmed setting id, so the factory reset is
the only way to reach their known values.  The reset turns the meter's
Bluetooth off, so it has to be turned back on afterwards.

The sequence (USB only - the write commands over BLE are unverified):

    0x30                      device info
    0x31 <6-byte local time>  set the clock
    0x35                      read the settings (the "before" snapshot)
    0x3b                      reset the settings (the stored records are kept)
    0x35                      read the settings again
    0x43 00 20 .. 01 ..       the sampling interval = 1 s
    0x43 00 04 .. 01 ..       the meter's Bluetooth on
    0x45 01                   start the recording
    0x35                      read the settings (the final snapshot)
"""

import asyncio
import time

from . import settings as settings_module


class RecoveryError(Exception):
    """The meter did not reach the known state."""


class KnownState:
    """The result of a reset to the known state."""

    def __init__(self):
        self.before = None
        self.after = None
        self.final = None
        self.info = None
        self.steps = []

    def to_dict(self):
        return {
            "before": self.before.to_dict() if self.before else None,
            "after": self.after.to_dict() if self.after else None,
            "final": self.final.to_dict() if self.final else None,
            "info": self.info,
            "steps": list(self.steps),
        }


async def reset_to_known_state(device, interval=1, bluetooth=True, record=True,
                               clock=None):
    """Reset the meter to the known state and return what happened.

    The settings are read before and after the reset, so the caller can show
    what the reset actually changed.
    """
    result = KnownState()

    async def step(name, action):
        result.steps.append(name)
        await action()

    await step("device info", device.device_info)
    result.info = device._info

    await step("set the clock", lambda: device.set_clock(clock or time.localtime()))
    await step("read the settings", device.read_settings)
    result.before = device._settings

    await step("reset the settings", device.reset_settings)
    await asyncio.sleep(0.5)
    await step("read the settings again", device.read_settings)
    result.after = device._settings

    await step("the interval = %d s" % interval,
               lambda: device.set_interval(interval))
    if bluetooth:
        await step("the meter's Bluetooth on", lambda: device.set_bluetooth(True))
    if record:
        await step("start the recording", device.start_recording)

    await step("read the settings one last time", device.read_settings)
    result.final = device._settings

    _check(result, interval, bluetooth)
    return result


def _check(result, interval, bluetooth):
    """Make sure the meter really is in the known state."""
    final = result.final
    problems = []
    if final.interval != interval:
        problems.append("the interval is %s s instead of %d s"
                        % (final.interval, interval))
    if bluetooth and not final.bluetooth:
        problems.append("the meter's Bluetooth is still off")
    if final.hold:
        problems.append("HOLD is still on")
    if final.difference_mode:
        problems.append("the difference mode is still %s"
                        % settings_module.DIFFERENCE_MODES.get(final.difference_mode))
    if problems:
        raise RecoveryError("; ".join(problems))
