"""The writable target state of the meter.

The meter has a state of its own: the sampling interval, the temperature
unit, HOLD, the auto power off and the *Device Recording*.  The app wants a
certain state - the one the readings make sense in - and puts the meter into
it when the link comes up.

This is **not** the known state (:mod:`ut325f.recovery`): the known state
is reached with the factory reset (`0x3b`), which is the only way to change
the settings that have no confirmed id.  The target state only writes the
settings that can be written, so it never erases anything and never resets
the meter.

The steps, in this order:

* the clock is set,
* the settings are read, to see what the meter has now,
* HOLD, the auto power off, the unit and the interval are written and read
  back once,
* the *Device Recording* is started last.

A meter that does not answer gets the same writes; the report then says
that the settings could not be read back, and the app tries again when the
link comes back.
"""

from . import settings as settings_module
from .device import DeviceError, DeviceTimeout
from .link.base import LinkError


class TargetStep:
    """One step of the target state."""

    __slots__ = ("name", "ok", "verified", "detail")

    def __init__(self, name, ok=False, verified=False, detail=""):
        self.name = name
        #: The step went through without an error.
        self.ok = ok
        #: The meter confirmed it (a read back matched).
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

    def __init__(self, target):
        #: The state the app wanted.
        self.target = dict(target)
        #: The settings before and after - ``None`` when the meter did not
        #: answer.
        self.before = None
        self.after = None
        #: The steps, in the order they were sent.
        self.steps = []
        #: What went wrong.
        self.errors = []

    @property
    def answered(self):
        """The meter answered the read back."""
        return self.after is not None

    @property
    def ok(self):
        """The meter is in the target state and it said so."""
        return self.answered and not self.errors

    def step(self, name, ok=True, verified=False, detail=""):
        self.steps.append(TargetStep(name, ok, verified, detail))
        if not ok:
            self.errors.append("%s: %s" % (name, detail))

    def to_dict(self):
        return {
            "before": self.before.to_dict() if self.before else None,
            "after": self.after.to_dict() if self.after else None,
            "target": dict(self.target),
            "steps": [step.to_dict() for step in self.steps],
            "errors": list(self.errors),
            "ok": self.ok,
            "answered": self.answered,
        }

    def __repr__(self):
        return "<TargetReport ok=%s steps=%d errors=%d>" % (
            self.ok, len(self.steps), len(self.errors))


async def apply_target_state(device, interval=1, unit="C", hold=False,
                             record=True, auto_power_off=False, clock=None,
                             sync_clock=True):
    """Put the meter into the writable target state and report what happened.

    ``clock`` is the time the meter is given (a ``time.struct_time``);
    ``None`` means the local time of the host.  With ``sync_clock=False``
    the clock is left alone.
    """
    values = {"hold": bool(hold), "auto_power_off": bool(auto_power_off),
              "unit": unit, "interval": int(interval)}
    report = TargetReport(dict(values, record=bool(record)))
    names = {
        "hold": "HOLD %s" % ("on" if hold else "off"),
        "auto_power_off": "the auto power off %s" % ("on" if auto_power_off else "off"),
        "unit": "the unit %s" % unit,
        "interval": "the interval = %d s" % int(interval),
    }

    try:
        if sync_clock:
            await device.set_clock(clock)
            report.step("set the clock")

        try:
            report.before = await device.read_settings()
            report.step("read the settings", verified=True)
        except DeviceTimeout as exc:
            report.step("read the settings", ok=False, detail=str(exc))

        report.after, problems = await device.write_settings(values)
        for field, name in names.items():
            code = settings_module.encode_value(field, values[field])
            verified = (report.after is not None
                        and report.after.get(field) == code)
            detail = "" if verified else (
                "the meter did not answer the read back" if report.after is None
                else "the meter still has %s" % settings_module.value_of(
                    field, report.after.get(field)))
            report.step(name, ok=verified, verified=verified, detail=detail)

        if record:
            await device.start_recording()
            report.step("start the recording")
    except (DeviceError, LinkError) as exc:
        report.errors.append(str(exc))

    return report
