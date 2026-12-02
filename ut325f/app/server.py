"""The web layer: the FastAPI app and everything it drives.

The app owns one foreground process: the device link, the MQTT publisher and
the HTTP server all live here.  The browser is only a view.

One **dispatcher** owns the fan-out.  It takes the samples of the device
and hands them to the history, the app log, the MQTT publisher, the SSE
broadcasters and the cached device state - in that order, so the MQTT
messages, the log file and the browser always agree.
"""

import asyncio
import json
import logging
import os
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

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
from .config import load as load_config
from .logging_setup import EventLog, RawCapture, SampleLog, setup_logging

LOG = logging.getLogger("ut325f.server")

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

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
        #: The meter does not answer - the settings are unknown.
        self._degraded = False
        self._degraded_reason = None
        #: The task that reads the state of the meter in the background.
        self._state_task = None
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
        await self._stop_state_loop()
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
            # The state of the meter is read in the background: the meter
            # answers a command when the next burst of the stream arrives,
            # and the readings must not wait for that.
            self._start_state_loop()
            await self.broadcast("link", self.link_state())
        return self.link_state()

    async def _teardown(self):
        await self._stop_state_loop()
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
                await self.device.set_bluetooth(True)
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
        return float(self.config.get("link", "command_timeout", 30.0))

    async def _refresh_device(self):
        """Read the device info, the settings and the record count.

        None of it is fatal: a meter that does not answer still pushes its
        measurement frames, and the readings are the point of the app.  The
        three commands are sent together, because the meter answers a
        command when the next burst of the stream arrives - one burst is
        enough for all of them.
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
            if self.link is not None:
                # The interval drives the stale timeout and the times of the
                # frames of a burst.
                self.link.interval = float(settings.interval or 1)
        else:
            self._log("warning", "the meter did not answer the settings")
            self._state["settings"] = None
        if count is not None:
            self._state["record_count"] = count
        else:
            self._log("warning", "the meter did not answer the record count")
        await self.broadcast("device", self.device_state())

    async def _enforce_state(self, blind=False):
        """Put the meter into the writable target state.

        A failure is not fatal: the meter may answer nothing at all and the
        samples still arrive.  The app then knows that the state of the
        meter is unknown, says so and tries again in the background.
        """
        if self.device is None:
            return None
        if not blind and not self.config.get("link", "enforce_state", True):
            return None
        if self.transport == "ble":
            # The control path over Bluetooth is read only (see the ADR).
            return None
        report = await target_module.apply_target_state(
            self.device,
            interval=TARGET_INTERVAL,
            unit=TARGET_UNIT,
            hold=TARGET_HOLD,
            record=TARGET_RECORD,
            auto_power_off=TARGET_AUTO_POWER_OFF,
            timeout=self._command_timeout(),
            verify=not blind,
            sync_clock=self.config.get("link", "sync_clock", True),
        )
        self._target_report = report
        if report.degraded:
            self._degraded = True
            self._degraded_reason = "the meter does not answer"
            # A stale value would be a lie - the settings are unknown now.
            self._state["settings"] = None
        else:
            self._degraded = False
            self._degraded_reason = None
            if report.after is not None:
                self._state["settings"] = report.after.to_dict()
        if report.ok:
            self._log("info", "the meter is in the target state")
        elif report.degraded:
            self._log("warning", "the meter does not answer: the target state "
                                  "was not applied (%s)"
                      % "; ".join(report.errors))
        else:
            self._log("warning", "the meter is not in the target state: %s"
                      % "; ".join(report.errors))
        await self.broadcast("device", self.device_state())
        return report

    def _target_ok(self):
        """The meter is in the target state."""
        return self._target_report is not None and self._target_report.ok

    def _start_state_loop(self):
        """Read the state of the meter in the background.

        The meter answers a command when the next burst of the measurement
        stream arrives, and that can take seconds.  The readings must not
        wait for that, so the state is read and enforced in the background.
        """
        if self._state_task is not None and not self._state_task.done():
            return
        self._state_task = asyncio.create_task(self._state_loop(),
                                               name="ut325f-state")

    async def _stop_state_loop(self):
        """Stop the background task that reads the state of the meter."""
        task, self._state_task = self._state_task, None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:  # pragma: no cover - defensive
            LOG.exception("the state task failed")

    async def _state_loop(self):
        """Read the state of the meter and put it into the target state.

        The app keeps the cyclic read running while the meter is quiet -
        the samples still arrive - and tries again every
        ``link.retry_seconds``, with a backoff, until the meter is in the
        target state.  One line per attempt, not one per second.
        """
        delay = self._retry_seconds()
        while self.device is not None:
            try:
                await self._refresh_device()
                await self._enforce_state()
            except Exception:
                LOG.exception("the state of the meter could not be read")
            if self._target_ok():
                return
            await asyncio.sleep(delay)
            # The backoff stays short: the link of this meter comes back
            # within a minute or two, and the readings are waiting for it.
            delay = min(delay * 2, 120.0)

    def _retry_seconds(self):
        """How long the app waits before it tries the meter again."""
        return max(0.1, float(self.config.get("link", "retry_seconds", 30)))

    async def _blind_target(self):
        """Send the target state without waiting for an answer.

        This is what a quiet meter gets: the writes go out, the app does not
        wait for the answer and the frames are expected to come back.  The
        state is read again in the background.
        """
        try:
            await self._enforce_state(blind=True)
        except Exception:
            LOG.exception("the blind target state failed")
        self._start_state_loop()

    def device_state(self):
        """The cached state of the device."""
        state = dict(self._state)
        if self.device is not None:
            state["recording"] = self.device.recording
        state["degraded"] = self._degraded
        state["degraded_reason"] = self._degraded_reason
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
        if state is LinkState.STALE:
            # The meter is quiet: it only sends a frame when the measurement
            # changes.  If the state of the meter is not known, the target
            # state is written without waiting for an answer - and the
            # state is read again in the background.
            if not self._target_ok():
                self._schedule(self._blind_target)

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


def create_app(config=None, runtime=None):
    """Build the FastAPI app."""
    config = config if config is not None else load_config()
    runtime = runtime if runtime is not None else Runtime(config)

    @asynccontextmanager
    async def lifespan(app):
        await runtime.start()
        try:
            yield
        finally:
            await runtime.stop()

    app = FastAPI(title="UT325F", version="0.1.0", docs_url="/api/docs",
                  lifespan=lifespan)
    app.state.runtime = runtime

    # -- the pages -----------------------------------------------------

    @app.get("/")
    async def index():
        return FileResponse(os.path.join(STATIC_DIR, "index.html"))

    # -- the state -----------------------------------------------------

    @app.get("/api/state")
    async def api_state():
        return runtime.snapshot()

    @app.get("/api/stream")
    async def api_stream(request: Request):
        queue = runtime.subscribe()

        async def events():
            try:
                yield "event: state\ndata: %s\n\n" % json.dumps(runtime.snapshot())
                while True:
                    try:
                        message = await asyncio.wait_for(queue.get(), 15.0)
                    except TimeoutError:
                        yield ": keep-alive\n\n"
                        continue
                    if message is None:
                        # The app is shutting down.
                        break
                    if await request.is_disconnected():
                        break
                    yield message
            finally:
                runtime.unsubscribe(queue)

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache",
                                          "X-Accel-Buffering": "no"})

    @app.get("/api/history")
    async def api_history(from_: float = Query(None, alias="from"),
                          to: float = Query(None),
                          max_points: int = Query(None)):
        series = runtime.history.series(from_, to, max_points)
        return series

    # -- the link ------------------------------------------------------

    @app.post("/api/link/connect")
    async def api_connect(body: dict = None):
        body = body or {}
        transport = body.get("transport", "usb")
        address = body.get("address")
        try:
            state = await runtime.connect(transport, address)
        except (LinkError, ValueError) as exc:
            return JSONResponse({"ok": False, "detail": str(exc)}, status_code=200)
        except Exception as exc:
            LOG.exception("the connect failed")
            return JSONResponse({"ok": False, "detail": str(exc)}, status_code=200)
        return {"ok": True, "detail": "connected over %s" % transport, "data": state}

    @app.post("/api/link/disconnect")
    async def api_disconnect():
        state = await runtime.disconnect()
        return {"ok": True, "detail": "disconnected", "data": state}

    @app.post("/api/link/switch")
    async def api_switch(body: dict = None):
        body = body or {}
        transport = body.get("transport")
        if transport not in ("usb", "ble"):
            return {"ok": False, "detail": "the transport must be 'usb' or 'ble'"}
        try:
            state = await runtime.switch(transport, body.get("address"))
        except Exception as exc:
            LOG.exception("the switch failed")
            return {"ok": False, "detail": str(exc)}
        return {"ok": True, "detail": "switched to %s" % transport, "data": state}

    @app.get("/api/ble/devices")
    async def api_ble_devices():
        from ..link.ble_link import scan_devices

        try:
            devices = await asyncio.to_thread(scan_devices)
        except Exception as exc:
            return {"ok": False, "detail": str(exc), "devices": []}
        return {"ok": True, "detail": "%d device(s)" % len(devices), "devices": devices}

    @app.post("/api/ble/pair")
    async def api_ble_pair(body: dict = None):
        body = body or {}
        address = body.get("address")
        if not address:
            return {"ok": False, "detail": "no address given"}
        output = await asyncio.to_thread(_pair_device, address)
        return {"ok": "Pairing successful" in output or "already paired" in output,
                "detail": output.strip()[-2000:], "output": output}

    # -- the configuration ----------------------------------------------

    @app.get("/api/config")
    async def api_config_get():
        return {"ok": True, "detail": "", "data": runtime.config.summary()}

    @app.put("/api/config")
    async def api_config_put(body: dict = None):
        body = body or {}
        applied = {}
        for section, values in body.items():
            if not isinstance(values, dict):
                continue
            for option, value in values.items():
                runtime.config.set(section, option, value)
                applied["%s.%s" % (section, option)] = value
        if "mqtt" in body:
            # The publisher is restarted, so the change takes effect at once.
            runtime._restart_mqtt()
        await runtime.broadcast("config", runtime.config.summary())
        await runtime.broadcast("mqtt", runtime.snapshot()["mqtt"])
        return {"ok": True, "detail": "saved %d value(s)" % len(applied),
                "data": applied}

    # -- MQTT ----------------------------------------------------------

    @app.post("/api/mqtt/test")
    async def api_mqtt_test(body: dict = None):
        """Check the broker without changing anything.

        The host, the port and the credentials of the request override the
        configured ones, so a broker can be tried before it is saved.
        """
        body = body or {}
        mqtt_config = dict(runtime.config.section("mqtt"))
        for key in ("host", "port", "username", "password", "prefix"):
            if body.get(key) is not None:
                mqtt_config[key] = body[key]
        publisher = mqtt_module.Publisher(
            host=mqtt_config.get("host", "localhost"),
            port=mqtt_config.get("port", 1883),
            username=mqtt_config.get("username", "") or None,
            password=mqtt_config.get("password", "") or None,
            prefix=mqtt_config.get("prefix", "UT325F"),
            change=mqtt_config.get("change", 0.05),
            heartbeat=mqtt_config.get("heartbeat", 60),
            min_publish=mqtt_config.get("min_publish", 10),
            client_id="ut325f-test-%d" % os.getpid())
        publisher.start()
        await asyncio.sleep(2.0)
        connected = publisher.connected
        error = publisher.to_dict()["error"]
        if connected:
            publisher._publish(publisher.topic("status"), "online")
        publisher.stop()
        return {"ok": connected, "detail": "the broker %s:%s answered"
                % (mqtt_config.get("host"), mqtt_config.get("port"))
                if connected else (error or "the broker did not answer")}

    # -- the device -----------------------------------------------------

    @app.post("/api/device/settings")
    async def api_device_settings(body: dict = None):
        body = body or {}
        if runtime.device is None:
            return {"ok": False, "detail": "the meter is not connected"}
        if runtime.transport == "ble":
            return {"ok": False,
                    "detail": "the control is only available over USB - the "
                              "Bluetooth link is read only"}
        values = {}
        for field, value in body.items():
            if field not in settings_module.WRITABLE_FIELDS:
                return {"ok": False, "detail": "%r cannot be written" % field}
            try:
                # The settings module knows what the meter must not get
                # (an interval of 0 switches its auto recording off).
                settings_module.encode_value(field, value)
            except (TypeError, ValueError) as exc:
                return {"ok": False, "detail": str(exc)}
            values[field] = value
        if not values:
            return {"ok": True, "detail": "there was nothing to write", "data": {}}
        try:
            # Every field is written and the settings are read back once:
            # the meter answers a command with the next burst of the stream,
            # so a read after every write would cost a burst per write.
            settings, problems = await runtime.device.write_settings(
                values, timeout=runtime._command_timeout())
        except (DeviceError, LinkError, ValueError) as exc:
            runtime._log("error", "the settings write failed: %s" % exc)
            return {"ok": False, "detail": str(exc), "data": values}
        if settings is not None:
            runtime._state["settings"] = settings.to_dict()
        runtime._log("info", "the settings were changed: %s" % values)
        await runtime.broadcast("device", runtime.device_state())
        if problems:
            # The writes went out, but the meter did not take them (or did
            # not answer at all) - so the state of the meter is unknown.
            detail = "; ".join(problems)
            runtime._log("error", "the settings write failed: %s" % detail)
            if settings is None:
                runtime._state["settings"] = None
            return {"ok": False, "detail": detail, "data": values}
        return {"ok": True, "detail": "the settings were changed", "data": values}

    @app.post("/api/device/clock")
    async def api_device_clock(body: dict = None):
        if runtime.device is None:
            return {"ok": False, "detail": "the meter is not connected"}
        if runtime.transport == "ble":
            return {"ok": False, "detail": "the control is only available over USB"}
        when = time.localtime()
        if body and body.get("timestamp"):
            when = time.localtime(float(body["timestamp"]))
        try:
            await runtime.device.set_clock(when)
        except (DeviceError, LinkError) as exc:
            return {"ok": False, "detail": str(exc)}
        runtime._log("info", "the clock of the meter was set")
        return {"ok": True, "detail": "the clock was set to %s" % time.asctime(when)}

    @app.post("/api/device/recording")
    async def api_device_recording(body: dict = None):
        body = body or {}
        action = body.get("action")
        if action not in ("start", "stop"):
            return {"ok": False, "detail": "the action must be 'start' or 'stop'"}
        if runtime.device is None:
            return {"ok": False, "detail": "the meter is not connected"}
        if runtime.transport == "ble":
            return {"ok": False, "detail": "the control is only available over USB"}
        try:
            if action == "start":
                await runtime.device.start_recording()
            else:
                await runtime.device.stop_recording()
        except (DeviceError, LinkError) as exc:
            return {"ok": False, "detail": str(exc)}
        runtime._state["recording"] = runtime.device.recording
        runtime._log("info", "the device recording was %sed" % action)
        await runtime.broadcast("device", runtime.device_state())
        return {"ok": True, "detail": "the recording was %sed" % action}

    @app.get("/api/device/known-state")
    async def api_device_known_state_preview():
        """What the reset to the known state would change."""
        return {"ok": True, "detail": "",
                "data": {"target": recovery.KNOWN_STATE,
                         "current": runtime.device_state().get("settings")}}

    @app.post("/api/device/known-state")
    async def api_device_known_state(body: dict = None):
        body = body or {}
        if not body.get("confirm"):
            return {"ok": False, "detail": "the known state needs a confirmation"}
        if runtime.device is None:
            return {"ok": False, "detail": "the meter is not connected"}
        if runtime.transport == "ble":
            return {"ok": False, "detail": "the control is only available over USB"}
        runtime._log("warning", "the meter is reset to the known state")
        result = None
        try:
            result = await recovery.reset_to_known_state(runtime.device)
        except Exception as exc:
            runtime._log("error", "the reset to the known state failed: %s" % exc)
            # The reset was sent even when the meter does not answer - that
            # is the point of it.  The steps that failed are reported, so
            # the user can see what happened.
            detail = str(exc)
            if result is not None and result.errors:
                detail = "%s (%s)" % (detail, "; ".join(result.errors))
            return {"ok": False, "detail": detail,
                    "data": result.to_dict() if result is not None else None}
        if result.final is not None:
            runtime._state["settings"] = result.final.to_dict()
        await runtime.broadcast("device", runtime.device_state())
        return {"ok": True, "detail": "the meter is in the known state",
                "data": result.to_dict()}

    # -- the records ----------------------------------------------------

    @app.get("/api/device/records/count")
    async def api_records_count():
        if runtime.device is None:
            return {"ok": False, "detail": "the meter is not connected"}
        try:
            count = await runtime.device.record_count()
        except (DeviceError, LinkError) as exc:
            return {"ok": False, "detail": str(exc)}
        runtime._state["record_count"] = count
        return {"ok": True, "detail": "%d stored record(s)" % count, "data": count}

    @app.post("/api/device/records/download")
    async def api_records_download(body: dict = None):
        body = body or {}
        if runtime.device is None:
            return {"ok": False, "detail": "the meter is not connected"}
        fmt = body.get("format", "csv")
        if fmt not in ("csv", "json", "html"):
            return {"ok": False,
                    "detail": "the format must be 'csv', 'json' or 'html'"}
        job = _Job(runtime, fmt, body.get("blocks"))
        runtime.jobs[job.id] = job
        job.start()
        return {"ok": True, "detail": "the download was started", "data": job.describe()}

    @app.get("/api/jobs/{job_id}")
    async def api_job(job_id: str):
        job = runtime.jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="no such job")
        return job.describe()

    @app.post("/api/jobs/{job_id}/cancel")
    async def api_job_cancel(job_id: str):
        job = runtime.jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="no such job")
        job.cancel()
        return {"ok": True, "detail": "the download was cancelled"}

    @app.get("/api/records")
    async def api_records():
        files = []
        directory = runtime.config.records_dir
        if os.path.isdir(directory):
            for name in sorted(os.listdir(directory), reverse=True):
                path = os.path.join(directory, name)
                if not os.path.isfile(path):
                    continue
                stat = os.stat(path)
                files.append({"name": name, "size": stat.st_size,
                              "modified": stat.st_mtime})
        return {"ok": True, "detail": "%d file(s)" % len(files), "files": files}

    @app.get("/api/records/{name}")
    async def api_record_file(name: str):
        directory = runtime.config.records_dir
        path = os.path.join(directory, os.path.basename(name))
        if not os.path.isfile(path):
            raise HTTPException(status_code=404, detail="no such file")
        return FileResponse(path, filename=os.path.basename(name))

    @app.get("/api/records/{name}/report")
    def api_record_report(name: str, download: int = Query(0)):
        """The report of a downloaded recording, as one HTML file.

        The report is generated on demand, so it always matches the file on
        disk.  With ``?download=1`` it comes as an attachment.

        The handler is not a coroutine: building the report of a whole
        meter takes a moment, and the event loop of the app must keep
        running the link while it happens.
        """
        directory = runtime.config.records_dir
        path = os.path.join(directory, os.path.basename(name))
        if not os.path.isfile(path):
            raise HTTPException(status_code=404, detail="no such file")
        if not path.lower().endswith((".csv", ".json")):
            raise HTTPException(status_code=404,
                                detail="there is no report for this file")
        try:
            records = report_module.load_records(path)
            html = report_module.build_report(
                records, _report_meta(runtime, path, records))
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        headers = {}
        if download:
            filename = os.path.basename(name) + ".html"
            headers["Content-Disposition"] = (
                'attachment; filename="%s"' % filename.replace('"', ""))
        return Response(content=html, media_type="text/html; charset=utf-8",
                        headers=headers)

    @app.post("/api/device/records/erase")
    async def api_records_erase(body: dict = None):
        body = body or {}
        if body.get("confirm") != "ERASE":
            return {"ok": False,
                    "detail": "the erase needs the confirmation 'ERASE'"}
        if runtime.device is None:
            return {"ok": False, "detail": "the meter is not connected"}
        if runtime.transport == "ble":
            return {"ok": False, "detail": "the control is only available over USB"}
        if runtime.busy():
            return {"ok": False, "detail": "a download is running - stop it first"}
        count = runtime._state.get("record_count")
        runtime._log("warning", "the stored records are erased", records=count)
        try:
            await runtime.device.erase_records()
        except (DeviceError, LinkError) as exc:
            runtime._log("error", "the erase failed: %s" % exc)
            return {"ok": False, "detail": str(exc)}
        runtime._log("warning", "the stored records are erased")
        await runtime._refresh_device()
        return {"ok": True, "detail": "the stored records are erased"}

    # -- the events -----------------------------------------------------

    @app.get("/api/events")
    async def api_events(lines: int = Query(100)):
        if runtime.event_log is None:
            return {"ok": True, "detail": "", "lines": []}
        tail = runtime.event_log.tail(lines)
        return {"ok": True, "detail": "%d line(s)" % len(tail), "lines": tail}

    if os.path.isdir(STATIC_DIR):
        app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    return app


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


def _pair_device(address):
    """Pair the meter with bluetoothctl (the output is the log)."""
    import subprocess
    import time

    try:
        process = subprocess.Popen(["bluetoothctl"], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True)
        process.stdin.write("agent on\n")
        process.stdin.flush()
        time.sleep(1)
        process.stdin.write("trust %s\n" % address)
        process.stdin.flush()
        process.stdin.write("pair %s\n" % address)
        process.stdin.flush()
        time.sleep(20)
        process.stdin.write("quit\n")
        process.stdin.flush()
        return process.communicate(timeout=10)[0]
    except (OSError, subprocess.SubprocessError) as exc:
        return "the pairing failed: %s" % exc
