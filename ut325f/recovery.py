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
it on the meter switches itself off after ten minutes, and with the meter
off the USB link stops passing data.

The sequence (USB only - the write commands over BLE are unverified):

    0x30                      device info
    0x31 <6-byte local time>  set the clock
    0x35                      read the settings (the "before" snapshot)
    0x3b                      reset the settings (this erases the stored records)
    0x35                      read the settings again
    0x43 00 20 .. 01 ..       the sampling interval = 1 s
    0x43 00 08 .. 00 ..       the meter's auto power off off
    0x43 00 04 .. 01 ..       the meter's Bluetooth on
    0x45 01                   start the recording
    0x35                      read the settings (the final snapshot)
"""

import asyncio
import time

from . import settings as settings_module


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

    The sequence has to work on a meter that does not answer any more - that
    is the whole point of it.  So the **writes come first** and the reads
    are only there to show what changed: a read that times out is reported
    but does not stop the sequence.  The writes (the reset, the interval,
    the auto power off, the Bluetooth and the recording) need no answer from
    the meter, so they go out even when the meter is silent - and they are
    not read back one by one, because a read in between would cost a burst
    of the stream that may not come at all.

    ``timeout`` is how long a read waits.  It is short on purpose: the reset
    is meant for a meter that does not answer, so waiting five seconds for
    every read would make the button feel broken.
    """
    result = KnownState()

    async def write(name, action):
        """A step that needs no answer from the meter."""
        result.steps.append(name)
        try:
            await action()
        except Exception as exc:
            result.errors.append("%s: %s" % (name, exc))

    async def read(name, action):
        """A step that reads from the meter - it may fail."""
        result.steps.append(name)
        try:
            return await action()
        except Exception as exc:
            result.errors.append("%s: %s" % (name, exc))
            return None

    def short(action):
        """The action with the short timeout of the reset."""
        return action(timeout=timeout)

    # The reads first, but they may fail: they are only for the report.
    result.info = await read("device info", lambda: short(device.device_info))
    await write("set the clock",
                lambda: device.set_clock(clock or time.localtime()))
    result.before = await read("read the settings",
                               lambda: short(device.read_settings))

    # The reset itself - this is the step that brings the meter back.
    await write("reset the settings", device.reset_settings)
    await asyncio.sleep(1.0)

    result.after = await read("read the settings again",
                              lambda: short(device.read_settings))
    await write("the interval = %d s" % interval,
                lambda: device.send_setting("interval", interval))
    # The factory reset turns the auto power off on again: with it on the
    # meter switches itself off after ten minutes, and with the meter off
    # the USB link stops passing data.
    await write("the auto power off off",
                lambda: device.send_setting("auto_power_off", 0))
    if bluetooth:
        await write("the meter's Bluetooth on",
                    lambda: device.send_setting("bluetooth", 1))
    if record:
        await write("start the recording", device.start_recording)

    result.final = await read("read the settings one last time",
                               lambda: short(device.read_settings))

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
