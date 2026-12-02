"""The writable target state of the meter.

The meter has a state of its own: the sampling interval, the temperature
unit, HOLD and the *Device Recording*.  The app wants a certain state - the
one the readings make sense in - and puts the meter into it when the link
comes up.

This is **not** the known state (:mod:`ut325f.recovery`): the known state
is reached with the factory reset (`0x3b`), which is the only way to change
the settings that have no confirmed id.  The target state only writes the
settings that can be written, so it never erases anything and never resets
the meter.

The order of the steps matters:

* the clock is set first - it needs no answer from the meter,
* the settings are read, to see what the meter has now,
* HOLD, the unit and the interval are written one after the other,
* the *Device Recording* is started **last**: a meter that ignores the
  commands while it records would swallow every step before it,
* the settings are read again, to see what took effect.

``verify=False`` sends the writes without waiting for an answer.  That is
the blind path for a meter that does not answer at all: the writes still go
out, the report then says "sent, not verified" and the app retries until
the meter talks again.
"""

import time

from . import protocol
from . import settings as settings_module


class TargetStep:
    """One step of the target state."""

    __slots__ = ("name", "ok", "verified", "detail")

    def __init__(self, name, ok=False, verified=False, detail=""):
        self.name = name
        #: The step went through without an error.
        self.ok = ok
        #: The meter confirmed it - a blind step is sent, but not verified.
        self.verified = verified
        #: Why the step failed, when it failed.
        self.detail = detail

    def to_dict(self):
        return {"name": self.name, "ok": self.ok,
                "verified": self.verified, "detail": self.detail}

    def __repr__(self):
        return "<TargetStep %s ok=%s verified=%s>" % (self.name, self.ok,
                                                      self.verified)


class TargetReport:
    """What happened while the target state was applied."""

    def __init__(self):
        #: The settings as they were before the target state was applied.
        self.before = None
        #: The settings as they were after it - ``None`` when the meter did
        #: not answer.
        self.after = None
        #: The steps, in the order they were sent.
        self.steps = []
        #: The steps that failed, and why.
        self.errors = []
        #: The state the app wanted.
        self.target = {}
        #: Whether the meter answered at all.
        self.answered = False

    @property
    def ok(self):
        """The meter is in the target state and it said so."""
        return self.answered and not self.errors

    @property
    def degraded(self):
        """The meter does not answer, so its state is unknown."""
        return not self.answered

    def to_dict(self):
        return {
            "before": self.before.to_dict() if self.before else None,
            "after": self.after.to_dict() if self.after else None,
            "target": dict(self.target),
            "steps": [step.to_dict() for step in self.steps],
            "errors": list(self.errors),
            "ok": self.ok,
            "degraded": self.degraded,
        }

    def __repr__(self):
        return "<TargetReport ok=%s steps=%d errors=%d>" % (
            self.ok, len(self.steps), len(self.errors))


async def apply_target_state(device, interval=1, unit="C", hold=False,
                              record=True, clock=None, timeout=30.0,
                              verify=True, sync_clock=True, auto_power_off=False):
    """Put the meter into the writable target state and report what happened.

    ``interval`` is the sampling interval in seconds, ``unit`` the
    temperature unit ("C", "F" or "K"), ``hold`` whether HOLD is on and
    ``record`` whether the *Device Recording* is started.

    ``auto_power_off=False`` switches the meter's own auto power off off.
    With it on, the meter switches itself off after a while - and with the
    meter off, the USB link stops passing data.

    ``clock`` is the time the meter is given; ``None`` means the local time
    of the host.  With ``sync_clock=False`` the clock is left alone.

    ``timeout`` is how long the meter has to answer.  It is generous: the
    answer comes with the next burst of the measurement stream, and that
    can take half a minute.

    ``verify=False`` is the blind path: the writes are sent and nothing is
    read back.  The report then lists the steps as "sent, not verified" and
    the app knows that the state of the meter is unknown.
    """
    report = TargetReport()
    report.target = {"interval": int(interval), "unit": unit,
                     "hold": bool(hold), "record": bool(record),
                     "auto_power_off": bool(auto_power_off)}

    # Everything goes out in one batch.  The meter answers a command when
    # the next burst of the measurement stream arrives, so one burst is
    # enough for the whole sequence - the writes are still in the right
    # order on the wire, and the recording is still the last one.
    sends = []
    steps = []

    if sync_clock:
        when = time.localtime() if clock is None else clock
        sends.append(protocol.cmd_set_rtc_payload(
            when.tm_year, when.tm_mon, when.tm_mday,
            when.tm_hour, when.tm_min, when.tm_sec))
        steps.append(("set the clock", None))

    if verify:
        sends.append(bytes([protocol.CMD_READ_SETTING]))
        steps.append(("read the settings", "before"))

    sends.append(protocol.cmd_set_setting_payload(
        protocol.SETTING_HOLD,
        settings_module.Settings().block_for("hold", 1 if hold else 0)))
    steps.append(("HOLD %s" % ("on" if hold else "off"), None))

    # The auto power off: with it on, the meter switches itself off after a
    # while - and with the meter off, the USB link stops passing data.
    sends.append(protocol.cmd_set_setting_payload(
        protocol.SETTING_AUTO_POWER_OFF,
        settings_module.Settings().block_for(
            "auto_power_off", 1 if auto_power_off else 0)))
    steps.append(("the auto power off %s" % ("on" if auto_power_off else "off"),
                  None))

    sends.append(protocol.cmd_set_setting_payload(
        protocol.SETTING_UNIT,
        settings_module.Settings().block_for(
            "unit", settings_module.unit_code(unit))))
    steps.append(("the unit %s" % unit, None))

    sends.append(protocol.cmd_set_interval_payload(int(interval)))
    steps.append(("the interval = %d s" % int(interval), None))

    # The recording is started last: a meter that ignores the commands
    # while it records must not swallow the steps above.
    if record:
        sends.append(protocol.cmd_recording_payload(True))
        steps.append(("start the recording", None))

    if verify:
        sends.append(bytes([protocol.CMD_READ_SETTING]))
        steps.append(("read the settings again", "after"))

    wants = [protocol.RESP_SETTING] * sum(1 for _name, kind in steps
                                          if kind is not None)

    error = None
    try:
        answers = await device.exchange(sends, wants, timeout=timeout)
    except Exception as exc:
        answers = []
        error = str(exc)

    if record and error is None:
        # The app started the recording, so it has to know about it - the
        # UI shows it.  The command is the last one of the batch, so it
        # only went out when nothing failed before it.
        device.note_recording(True)

    settings = []
    for answer in answers:
        if answer is None:
            settings.append(None)
            continue
        try:
            settings.append(settings_module.Settings.decode(answer.body))
        except ValueError as exc:
            settings.append(None)
            error = error or str(exc)

    for name, kind in steps:
        step = TargetStep(name)
        report.steps.append(step)
        if kind is None:
            # A write: it went out, but the meter does not answer it.
            step.ok = error is None
            step.verified = False
            if error is not None:
                step.detail = error
                report.errors.append("%s: %s" % (name, error))
            continue
        value = settings.pop(0) if settings else None
        step.ok = value is not None
        step.verified = value is not None
        if value is None:
            detail = error or ("the meter did not answer the command 0x%02x"
                                % protocol.CMD_READ_SETTING)
            step.detail = detail
            report.errors.append("%s: %s" % (name, detail))
        elif kind == "before":
            report.before = value
        else:
            report.after = value

    report.answered = report.after is not None
    if report.after is not None:
        report.errors.extend(_problems(report.after, report.target))

    return report


def _problems(settings, target):
    """What does not match the target state."""
    problems = []
    if settings.interval != target["interval"]:
        problems.append("the interval is %s s instead of %d s"
                        % (settings.interval, target["interval"]))
    if settings.unit != settings_module.unit_code(target["unit"]):
        problems.append("the unit is %s instead of %s"
                        % (settings_module.unit_name(settings.unit),
                           target["unit"]))
    if bool(settings.hold) != bool(target["hold"]):
        problems.append("HOLD is %s instead of %s"
                        % ("on" if settings.hold else "off",
                           "on" if target["hold"] else "off"))
    if bool(settings.auto_power_off) != bool(target.get("auto_power_off")):
        problems.append("the auto power off is %s instead of %s"
                        % ("on" if settings.auto_power_off else "off",
                           "on" if target.get("auto_power_off") else "off"))
    return problems
