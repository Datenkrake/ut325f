"""Bringing the meter back into a known state.

The meter can end up showing a clock badge and a difference mode instead of
live readings, and stop pushing measurement frames.  The vendor's own app
recovers from that with a settings reset.  The reset erases the stored
records - it did on 2026-12-01, when the 4439 records of the meter were
gone after a few resets - so it is only a button, never something the app
does on its own.

Several settings (HOLD, the difference mode, the measure mode, the unit and
the mains frequency) have no confirmed setting id, so the factory reset is
the only way to reach their known values.  The reset turns the meter's
Bluetooth off, so it has to be turned back on afterwards - and it turns the
auto power off on again, which has to be turned off afterwards as well: with
it on the meter switches itself off after ten minutes.

The sequence (USB only - the write commands over BLE are unverified):

    0x30                      device info
    0x31 <6-byte local time>  set the clock
    0x35                      read the settings (the "before" snapshot)
    0x3b                      reset the settings (this erases the stored records)
    0x35                      read the settings again
    0x43 00 20 .. 01 ..       the sampling interval = 1 s
    0x43 00 08 .. 00 ..       the meter's auto power off off
    0x43 00 04 .. 01 ..       the meter's Bluetooth on
    0x35                      read the settings (the final snapshot)
    0x45 01                   start the recording
"""

import asyncio

from . import settings as settings_module
from .device import DeviceError
from .link.base import LinkError


#: The settings of the known state, in the shape of ``Settings.to_dict()``:
#: what the factory reset brings, plus what the sequence writes after it.
#: The UI shows this table before the user confirms the reset.
KNOWN_STATE = {
    "hold": False,
    "measure_mode_name": "normal",
    "difference_mode_name": "normal",
    "unit": "C",
    "mains_frequency_name": "50 Hz",
    "interval": 1,
    "bluetooth": True,
    "auto_power_off": False,
}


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
        #: The steps that failed.  A failed read is not fatal - the writes
        #: go out anyway.
        self.errors = []

    def to_dict(self):
        return {
            "before": self.before.to_dict() if self.before else None,
            "after": self.after.to_dict() if self.after else None,
            "final": self.final.to_dict() if self.final else None,
            "info": self.info,
            "steps": list(self.steps),
            "errors": list(self.errors),
        }


async def reset_to_known_state(device, interval=1, bluetooth=True, record=True,
                               clock=None, timeout=2.0):
    """Reset the meter to the known state and return what happened.

    The reads are only there to show what changed: one that is not answered
    is reported, but the writes go out anyway - the reset is the button for
    a meter that misbehaves.  ``timeout`` is how long a read waits.
    """
    result = KnownState()

    async def step(name, action):
        result.steps.append(name)
        try:
            return await action()
        except (DeviceError, LinkError) as exc:
            result.errors.append("%s: %s" % (name, exc))
            return None

    result.info = await step("device info",
                             lambda: device.device_info(timeout=timeout))
    await step("set the clock", lambda: device.set_clock(clock))
    result.before = await step("read the settings",
                               lambda: device.read_settings(timeout=timeout))

    await step("reset the settings", device.reset_settings)
    # Not measured: the meter is given a moment to come back from the reset
    # before it is asked again.
    await asyncio.sleep(1.0)
    result.after = await step("read the settings again",
                              lambda: device.read_settings(timeout=timeout))

    # The factory reset turns the Bluetooth off and the auto power off on.
    values = {"interval": interval, "auto_power_off": False}
    if bluetooth:
        values["bluetooth"] = True
    written = await step("write the interval, the auto power off and the Bluetooth",
                         lambda: device.write_settings(values, timeout=timeout))
    if written is not None:
        result.final, problems = written
        result.errors.extend(problems)
    if record:
        await step("start the recording", device.start_recording)

    _check(result, interval, bluetooth)
    return result


def _check(result, interval, bluetooth):
    """Make sure the meter really is in the known state.

    The meter that needed the reset usually does not answer, so the final
    read may be missing.  Then the reset cannot be verified - but it was
    still sent, and that is what the user asked for.
    """
    final = result.final
    if final is None:
        if result.errors:
            raise RecoveryError(
                "the reset was sent, but the meter does not answer: %s"
                % "; ".join(result.errors))
        raise RecoveryError("the reset was sent, but the meter does not answer")

    problems = []
    if final.interval != interval:
        problems.append("the interval is %s s instead of %d s"
                        % (final.interval, interval))
    if bluetooth and not final.bluetooth:
        problems.append("the meter's Bluetooth is still off")
    if final.auto_power_off:
        problems.append("the auto power off is still on")
    if final.hold:
        problems.append("HOLD is still on")
    if final.difference_mode:
        problems.append("the difference mode is still %s"
                        % settings_module.DIFFERENCE_MODES.get(final.difference_mode))
    if problems:
        raise RecoveryError("; ".join(problems))
