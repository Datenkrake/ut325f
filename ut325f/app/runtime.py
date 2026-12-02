"""The runtime of the app: the meter session and everything it drives.

The runtime owns one foreground process (ADR 2): the device link, the MQTT
publisher, the logs and the browsers.  The web layer (:mod:`.server`) only
translates HTTP into the operations of the runtime.

One **dispatcher** owns the fan-out.  It takes the samples of the device
and hands them to the history, the app log, the MQTT publisher and the SSE
broadcasters - in that order, so the MQTT messages, the log file and the
browser always agree.
"""

import asyncio
import json
import logging
import os
import time

from .. import history as history_module
from .. import records as records_module
from .. import recovery
from .. import settings as settings_module
from .. import target as target_module
from ..device import Device, DeviceError
from ..link.base import LinkError, LinkState
from ..link.ble_link import find_meter as ble_find_meter
from ..link.serial_link import SerialLink
from ..link.simulator import SimulatorLink
from . import mqtt as mqtt_module
from . import report as report_module
from .logging_setup import EventLog, RawCapture, SampleLog, setup_logging

LOG = logging.getLogger("ut325f.server")


class Refused(Exception):
    """The app refuses an operation; the message is the reason for the UI."""


#: The state the app puts the meter into: the readings only make sense in it.
TARGET_INTERVAL = 1
TARGET_UNIT = "C"
TARGET_HOLD = False
TARGET_RECORD = True
#: The meter must not switch itself off - with it off, the USB link stops
#: passing data.
TARGET_AUTO_POWER_OFF = False


class Runtime:
    """Everything the app owns: the link, the device, the log and the MQTT."""

    def __init__(self, config):
        self.config = config
        self.device = None
        self.link = None
        self.transport = None
        self.history = history_module.History(
            retention=config.get("history", "retention_hours", 24) * 3600,
            max_points=config.get("history", "max_points", 2000))
        self.sample_log = None
        self.event_log = None
        self.raw_capture = None
        self.mqtt = None
        self.jobs = {}
        self._subscribers = set()
        self._dispatcher = None
        self._lock = asyncio.Lock()
        self._samples = asyncio.Queue(maxsize=1000)
        self._state = {
            "info": None,
            "settings": None,
            "recording": False,
            "record_count": None,
        }
        self._last_error = None
        self._loop = None
        #: The report of the last target state application.
        self._target_report = None
        #: The task that reads the meter and applies the target state.
        self._sync_task = None
        #: The number of corrupt frames the link has dropped so far.
        self._bad_frames = 0

    # -- the life cycle -------------------------------------------------

    async def start(self):
        """Open the log, the MQTT publisher and the transport."""
        setup_logging(self.config.data_dir)
        self._loop = asyncio.get_running_loop()
        directory = self.config.data_dir
        os.makedirs(directory, exist_ok=True)
        os.makedirs(self.config.records_dir, exist_ok=True)

        self.event_log = EventLog(
            os.path.join(directory, self.config.get("log", "events", "app.log")),
            rotate_bytes=self.config.get("log", "rotate_bytes", 10 * 1024 * 1024),
            rotate_days=self.config.get("log", "rotate_days", 1),
            keep=self.config.get("log", "keep", 7))
        self.sample_log = SampleLog(
            os.path.join(directory, self.config.get("log", "samples", "samples.csv")),
            rotate_bytes=self.config.get("log", "rotate_bytes", 10 * 1024 * 1024),
            rotate_days=self.config.get("log", "rotate_days", 1),
            keep=self.config.get("log", "keep", 7))
        if self.config.get("log", "raw_frames", False):
            self.raw_capture = RawCapture(os.path.join(directory, "frames.bin"))

        self._setup_mqtt()
        self._dispatcher = asyncio.create_task(self._dispatch(), name="ut325f-dispatch")

        transport = self.config.get("link", "transport", "usb")
        try:
            await self.connect(transport)
        except Exception as exc:
            self._log("error", "could not open the %s link: %s" % (transport, exc))
            LOG.warning("could not open the %s link: %s", transport, exc)

    async def stop(self):
        """Close everything, in the reverse order."""
        await self._stop_sync()
        # The browsers are told that the stream is over: an open SSE
        # connection would keep the server from shutting down.
        self._close_subscribers()
        if self._dispatcher is not None:
            self._dispatcher.cancel()
            try:
                await self._dispatcher
            except asyncio.CancelledError:
                pass
            self._dispatcher = None
        if self.mqtt is not None:
            self.mqtt.stop()
            self.mqtt = None
        if self.device is not None:
            try:
                await self.device.stop()
            except Exception:
                pass
            self.device = None
        if self.raw_capture is not None:
            self.raw_capture.close()
            self.raw_capture = None
        if self.sample_log is not None:
            self.sample_log.close()
            self.sample_log = None
        if self.event_log is not None:
            self.event_log.close()
            self.event_log = None

    def _setup_mqtt(self):
        """Start the MQTT publisher, when it is switched on."""
        if not self.config.get("mqtt", "enabled", False):
            return
        self.mqtt = mqtt_module.Publisher(
            host=self.config.get("mqtt", "host", "localhost"),
            port=self.config.get("mqtt", "port", 1883),
            username=self.config.get("mqtt", "username", "") or None,
            password=self.config.get("mqtt", "password", "") or None,
            prefix=self.config.get("mqtt", "prefix", "UT325F"),
            change=self.config.get("mqtt", "change", 0.05),
            heartbeat=self.config.get("mqtt", "heartbeat", 60),
            min_publish=self.config.get("mqtt", "min_publish", 10))
        self.mqtt.start()

    def _restart_mqtt(self):
        """Apply a changed MQTT configuration without a restart."""
        if self.mqtt is not None:
            self.mqtt.stop()
            self.mqtt = None
        self._setup_mqtt()

    # -- the log --------------------------------------------------------

    def _log(self, level, message, **fields):
        LOG.log(getattr(logging, level.upper(), logging.INFO), message)
        if self.event_log is not None:
            self.event_log.log(level, message, **fields)

    # -- the transport --------------------------------------------------

    def make_link(self, transport, address=None):
        """Build the link of a transport."""
        if transport == "simulator":
            return SimulatorLink(on_frame=self._on_frame)
        if transport == "ble":
            from ..link.ble_link import BleLink

            address = address or self.config.get("link", "ble_address", "")
            if not address:
                # Every meter has its own address, so it is looked up.
                address = ble_find_meter() or ""
            return BleLink(address, on_frame=self._on_frame)
        if transport == "usb":
            # The node is not resolved here: the link looks it up every
            # time it opens the port, because the meter re-enumerates
            # when the cable is plugged in again.
            return SerialLink(self.config.get("link", "port", "/dev/ttyUSB0"),
                              self.config.get("link", "baud", 115200),
                              on_frame=self._on_frame)
        raise ValueError("unknown transport %r" % (transport,))

    async def connect(self, transport, address=None):
        """Open a transport and start the device on it."""
        async with self._lock:
            await self._teardown()
            link = self.make_link(transport, address)
            device = Device(link, timeout=self._command_timeout(),
                            on_sample=self._on_sample, on_state=self._on_state)
            await device.start()
            self.link = link
            self.device = device
            self.transport = transport
            self._log("info", "connected over %s" % transport, transport=transport)
            # The meter is read and put into the target state in the
            # background, so the connect does not wait for its answers.
            self._start_sync()
            await self.broadcast("link", self.link_state())
        return self.link_state()

    async def _teardown(self):
        await self._stop_sync()
        if self.device is not None:
            try:
                await self.device.stop()
            except Exception:
                pass
            self.device = None
            self.link = None

    async def disconnect(self):
        """Close the transport."""
        async with self._lock:
            await self._teardown()
            self.transport = None
            self._log("info", "disconnected")
            await self.broadcast("link", self.link_state())
        return self.link_state()

    async def switch(self, transport, address=None):
        """Hand the meter over from one transport to the other.

        The Bluetooth setting of the meter is turned on first (over USB),
        because a factory reset turns it off.  If the new transport does not
        deliver a frame, the old one is opened again and the reason is
        reported.
        """
        old = self.transport
        if old == "usb" and transport == "ble":
            try:
                await self.device.write_settings({"bluetooth": True})
            except Exception as exc:
                self._log("warning", "could not turn the meter's Bluetooth on: %s" % exc)
        try:
            return await self.connect(transport, address)
        except Exception as exc:
            self._log("error", "the switch to %s failed: %s" % (transport, exc))
            if old:
                try:
                    await self.connect(old)
                except Exception:
                    pass
            raise

    # -- the device state -----------------------------------------------

    def _command_timeout(self):
        """How long a command waits for the meter."""
        return float(self.config.get("link", "command_timeout", 5.0))

    async def _refresh_device(self):
        """Read the device info, the settings and the record count.

        None of it is fatal: a meter that does not answer still pushes its
        measurement frames, and the readings are the point of the app.
        """
        if self.device is None:
            return
        timeout = self._command_timeout()
        try:
            info, settings, count = await self.device.read_state(timeout=timeout)
        except Exception as exc:
            self._log("warning", "could not read the state of the meter: %s" % exc)
            return
        if info is not None:
            self._state["info"] = info
        else:
            self._log("warning", "the meter did not answer the device info")
        if settings is not None:
            self._state["settings"] = settings.to_dict()
        else:
            self._log("warning", "the meter did not answer the settings")
            self._state["settings"] = None
        if count is not None:
            self._state["record_count"] = count
        else:
            self._log("warning", "the meter did not answer the record count")
        await self.broadcast("device", self.device_state())

    async def _enforce_state(self):
        """Put the meter into the writable target state.

        A meter that does not answer is not fatal: the samples still arrive,
        the settings are shown as unknown and the next sync tries again.
        """
        if self.device is None:
            return None
        if not self.config.get("link", "enforce_state", True):
            return None
        if self.read_only:
            return None
        report = await target_module.apply_target_state(
            self.device,
            interval=TARGET_INTERVAL,
            unit=TARGET_UNIT,
            hold=TARGET_HOLD,
            record=TARGET_RECORD,
            auto_power_off=TARGET_AUTO_POWER_OFF,
            sync_clock=self.config.get("link", "sync_clock", True),
        )
        self._target_report = report
        # A stale value would be a lie: without an answer the settings are
        # unknown.
        self._state["settings"] = (report.after.to_dict()
                                   if report.after is not None else None)
        if report.ok:
            self._log("info", "the meter is in the target state")
        elif not report.answered:
            self._log("warning", "the meter did not answer: %s"
                      % "; ".join(report.errors))
        else:
            self._log("warning", "the meter is not in the target state: %s"
                      % "; ".join(report.errors))
        await self.broadcast("device", self.device_state())
        return report

    def _target_ok(self):
        """The meter is in the target state."""
        return self._target_report is not None and self._target_report.ok

    def _start_sync(self):
        """Read the meter and apply the target state, in the background."""
        if self._sync_task is not None and not self._sync_task.done():
            return
        self._sync_task = asyncio.create_task(self._sync_meter(),
                                              name="ut325f-sync")

    async def _stop_sync(self):
        """Stop the background sync, if it runs."""
        task, self._sync_task = self._sync_task, None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:  # pragma: no cover - defensive
            LOG.exception("the sync of the meter failed")

    async def _sync_meter(self):
        """Read the state of the meter and put it into the target state.

        One pass.  When the meter did not answer, the next pass comes when
        the link is connected again (see :meth:`_on_state`).
        """
        try:
            await self._refresh_device()
            await self._enforce_state()
        except Exception:
            LOG.exception("the state of the meter could not be read")

    async def _resync(self):
        """The link is back: sync the meter if it is not in the target state."""
        if self.device is not None and not self._target_ok():
            self._start_sync()

    def device_state(self):
        """The cached state of the device."""
        state = dict(self._state)
        if self.device is not None:
            state["recording"] = self.device.recording
        state["target"] = (self._target_report.to_dict()
                           if self._target_report is not None else None)
        return state

    def link_state(self):
        """The state of the link, for the UI."""
        if self.link is None:
            return {"transport": self.transport, "state": LinkState.DISCONNECTED.value,
                    "age_s": None, "rate_hz": None, "error": None,
                    "bad_frames": 0}
        age = self.link.age()
        return {
            "transport": self.link.transport,
            "state": self.link.state.value,
            "age_s": round(age, 2) if age is not None else None,
            "rate_hz": self.link.rate(),
            "error": self.link.error,
            "bad_frames": self.link.bad_frames,
        }

    # -- the dispatcher --------------------------------------------------

    def _on_frame(self, raw):
        """Called for every frame, from the transport's worker thread."""
        if self.raw_capture is not None:
            self.raw_capture.write(raw)
        self._check_bad_frames()

    def _check_bad_frames(self):
        """Report the frames the link had to drop.

        The link resynchronises on the next sync marker, so a corrupt frame
        is invisible - unless somebody counts them.  A number that grows
        means the USB link is losing bytes.
        """
        if self.link is None:
            return
        bad = self.link.bad_frames
        if bad <= self._bad_frames:
            self._bad_frames = bad
            return
        dropped = bad - self._bad_frames
        self._bad_frames = bad
        self._log("warning", "%d corrupt frame(s) dropped by the link" % dropped)

    def _on_sample(self, sample):
        """Called for every measurement frame, in the event loop."""
        try:
            self._samples.put_nowait(sample)
        except asyncio.QueueFull:
            pass

    def _on_state(self, state, error):
        """Called when the link changes its state.

        The change goes to the browsers right away: a link that goes stale
        has to be visible in the UI, not only in the log.
        """
        LOG.info("the link is %s%s", state.value, " (%s)" % error if error else "")
        self._schedule_broadcast("link", self.link_state())
        if state is LinkState.CONNECTED:
            # The meter talks again - a meter that was switched off and on
            # has lost what the app wrote, and one that did not answer may
            # answer now.
            self._schedule(self._resync)

    async def _dispatch(self):
        """The one place where a sample is handed to everyone."""
        while True:
            sample = await self._samples.get()
            try:
                self.history.add(sample)
                if self.sample_log is not None:
                    self.sample_log.write(sample, self.transport or "usb")
                if self.mqtt is not None:
                    values, flags = mqtt_module.readings_of(sample)
                    self.mqtt.publish(values, flags, unit=sample.unit)
                await self.broadcast("sample", sample.to_dict())
            except Exception:
                LOG.exception("the dispatcher failed on a sample")

    # -- the SSE ---------------------------------------------------------

    async def broadcast(self, kind, data):
        """Send an event to every open browser."""
        message = "event: %s\ndata: %s\n\n" % (kind, json.dumps(data))
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                pass

    def _schedule_broadcast(self, kind, data):
        """Send an event to the browsers from another thread.

        The link calls back from its worker thread, so the message has to go
        through the event loop of the app.
        """
        self._schedule(lambda: self.broadcast(kind, data))

    def _schedule(self, factory):
        """Run a coroutine in the event loop of the app, from any thread."""
        loop = self._loop
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(
                lambda: asyncio.ensure_future(factory()))
        except RuntimeError:  # the loop is gone
            pass

    def subscribe(self):
        """A queue of the SSE messages for one browser."""
        queue = asyncio.Queue(maxsize=1000)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue):
        """A browser is gone."""
        self._subscribers.discard(queue)

    def _close_subscribers(self):
        """Tell every browser that the stream is over."""
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(None)
            except asyncio.QueueFull:
                pass

    # -- the state -------------------------------------------------------

    def snapshot(self):
        """The full state of the app, for the UI."""
        return {
            "link": self.link_state(),
            "device": self.device_state(),
            "mqtt": self.mqtt.to_dict() if self.mqtt is not None else {
                "enabled": False, "connected": False, "host": None, "port": None,
                "prefix": self.config.get("mqtt", "prefix", "UT325F"),
                "error": None, "status": None},
            "config": self.config.summary(),
            "history": {"count": len(self.history)},
            "error": self._last_error,
        }

    def busy(self):
        """Is a record download running?"""
        return any(job.state == "running" for job in self.jobs.values())

    # -- the operations of the meter --------------------------------------
    #
    # Everything the UI can ask of the meter goes through these methods.
    # They hold the rules - the meter has to be connected, the control is
    # USB only (ADR 3), a download blocks the erase - and they keep the
    # cached state, the log and the browsers up to date.  A refusal is a
    # :class:`Refused` with the reason; a meter that fails raises its own
    # DeviceError or LinkError.

    @property
    def read_only(self):
        """The control path over Bluetooth is read only (ADR 3)."""
        return self.transport == "ble"

    def _control(self):
        """The device, if the meter may be controlled now."""
        if self.device is None:
            raise Refused("the meter is not connected")
        if self.read_only:
            raise Refused("the control is only available over USB - the "
                          "Bluetooth link is read only")
        return self.device

    async def change_settings(self, values):
        """Write the settings the user changed and read them back once."""
        device = self._control()
        for field, value in values.items():
            if field not in settings_module.WRITABLE_FIELDS:
                raise Refused("%r cannot be written" % field)
            # The settings module knows what the meter must not get (an
            # interval of 0 switches its auto recording off).
            settings_module.encode_value(field, value)
        if not values:
            return "there was nothing to write"
        try:
            settings, problems = await device.write_settings(
                values, timeout=self._command_timeout())
        except (DeviceError, LinkError) as exc:
            self._log("error", "the settings write failed: %s" % exc)
            raise
        self._state["settings"] = settings.to_dict() if settings else None
        self._log("info", "the settings were changed: %s" % values)
        await self.broadcast("device", self.device_state())
        if problems:
            detail = "; ".join(problems)
            self._log("error", "the settings write failed: %s" % detail)
            raise Refused(detail)
        return "the settings were changed"

    async def set_clock(self, when):
        """Set the clock of the meter."""
        await self._control().set_clock(when)
        self._log("info", "the clock of the meter was set")
        return "the clock was set to %s" % time.asctime(when)

    async def set_recording(self, start):
        """Start or stop the device recording."""
        device = self._control()
        if start:
            await device.start_recording()
        else:
            await device.stop_recording()
        action = "started" if start else "stopped"
        self._log("info", "the device recording was %s" % action)
        await self.broadcast("device", self.device_state())
        return "the recording was %s" % action

    def known_state_preview(self):
        """The known state and the settings the meter has now."""
        return {"target": recovery.KNOWN_STATE,
                "current": self._state.get("settings")}

    async def reset_to_known_state(self):
        """The factory reset and the writes after it (see recovery)."""
        device = self._control()
        self._log("warning", "the meter is reset to the known state")
        try:
            result = await recovery.reset_to_known_state(device)
        except Exception as exc:
            self._log("error", "the reset to the known state failed: %s" % exc)
            raise
        if result.final is not None:
            self._state["settings"] = result.final.to_dict()
        await self.broadcast("device", self.device_state())
        return result

    async def record_count(self):
        """Ask the meter for the number of stored records."""
        if self.device is None:
            raise Refused("the meter is not connected")
        count = await self.device.record_count()
        self._state["record_count"] = count
        return count

    def start_download(self, fmt, blocks=None):
        """Start a download of the stored records; returns the job."""
        if self.device is None:
            raise Refused("the meter is not connected")
        if fmt not in ("csv", "json", "html"):
            raise Refused("the format must be 'csv', 'json' or 'html'")
        job = _Job(self, fmt, blocks)
        self.jobs[job.id] = job
        job.start()
        return job

    async def erase_records(self):
        """Erase the stored records - destructive."""
        device = self._control()
        if self.busy():
            raise Refused("a download is running - stop it first")
        self._log("warning", "the stored records are erased",
                  records=self._state.get("record_count"))
        try:
            await device.erase_records()
        except (DeviceError, LinkError) as exc:
            self._log("error", "the erase failed: %s" % exc)
            raise
        await self._refresh_device()
        return "the stored records are erased"

    async def update_config(self, body):
        """Save configuration values; the MQTT publisher follows at once."""
        applied = {}
        for section, values in body.items():
            if not isinstance(values, dict):
                continue
            for option, value in values.items():
                self.config.set(section, option, value)
                applied["%s.%s" % (section, option)] = value
        if "mqtt" in body:
            self._restart_mqtt()
        await self.broadcast("config", self.config.summary())
        await self.broadcast("mqtt", self.snapshot()["mqtt"])
        return applied

    def report_meta(self, path, records):
        """The header of the report of a downloaded recording."""
        return _report_meta(self, path, records)


class _Job:
    """A running record download."""

    def __init__(self, runtime, fmt, blocks=None):
        self.id = "job-%d" % int(time.time() * 1000)
        self.runtime = runtime
        self.format = fmt
        self.blocks = blocks
        self.state = "running"
        self.detail = ""
        self.progress = 0.0
        self.download = None
        self.path = None
        self.records = 0

    def start(self):
        self.task = asyncio.create_task(self._run())

    def cancel(self):
        if self.download is not None:
            self.download.cancel()

    def describe(self):
        progress = self.progress
        if self.download is not None:
            progress = self.download.progress
        return {"id": self.id, "state": self.state, "detail": self.detail,
                "progress": progress, "path": self.path,
                "records": self.records}

    async def _run(self):
        runtime = self.runtime
        try:
            self.download = records_module.RecordDownload(runtime.device,
                                                          block_count=self.blocks)
            await self.download.run()
            if not self.download.records:
                # Nothing came back: the meter did not answer the download
                # command.  No file is written - an empty one would look
                # like a download that worked.
                self.state = "error"
                self.detail = self.download.error or (
                    "the meter did not answer the download command 0x32")
                runtime._log("error", "the download failed: %s" % self.detail)
                return
            stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
            name = "ut325f-%s.%s" % (stamp, self.format)
            self.path = os.path.join(runtime.config.records_dir, name)
            if self.format == "json":
                records_module.write_json(self.path, self.download.records)
            elif self.format == "html":
                report_module.write_report(
                    self.path, self.download.records,
                    _report_meta(runtime, self.path, self.download.records))
            else:
                records_module.write_csv(self.path, self.download.records)
            self.records = len(self.download.records)
            self.progress = 1.0
            self.state = "done"
            self.detail = "%d record(s) written to %s" % (self.records, name)
            missing = self.download.missing
            if missing:
                self.detail += " - %d block(s) did not arrive: %s" % (
                    len(missing), ", ".join(str(index) for index in missing[:10]))
                runtime._log("warning", self.detail)
            else:
                runtime._log("info", self.detail)
        except Exception as exc:
            self.state = "error"
            self.detail = str(exc)
            runtime._log("error", "the download failed: %s" % exc)
        finally:
            self.download = None


def _report_meta(runtime, path, records, reference=None):
    """What the header of the report shows.

    The reference is the time of the file: the year of the records is
    corrected against it, because the meter keeps the year byte it was
    given and the app wrote a wrong one for a while.
    """
    if reference is None:
        try:
            reference = os.path.getmtime(path)
        except OSError:
            reference = time.time()
    state = runtime.device_state()
    info = state.get("info") or {}
    settings = state.get("settings") or {}
    labels = runtime.config.get("channels", "labels") or ["CH1", "CH2", "CH3", "CH4"]
    firmware = ""
    if info.get("firmware_major") is not None:
        firmware = "%s.%s" % (info.get("firmware_major"),
                              info.get("firmware_minor"))
    return {
        "file": os.path.basename(path),
        "count": len(records),
        "meter": info.get("name") or "",
        "firmware": firmware,
        "labels": labels,
        "unit": _unit_label(settings.get("unit")),
        "reference": reference,
        "max_points": runtime.config.get("record", "max_points", 5000),
    }


def _unit_label(unit):
    """The unit of the readings as it is written."""
    return {"C": "°C", "F": "°F", "K": "K"}.get(unit, unit or "°C")
