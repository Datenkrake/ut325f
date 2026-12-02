"""The web layer: the FastAPI app.

The routes translate HTTP into the operations of the :class:`Runtime`
(:mod:`.runtime`) and its answers back into JSON; the rules live in the
runtime.  Every route of the meter answers ``{"ok": ..., "detail": ...}``.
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

from ..device import DeviceError
from ..link.base import LinkError
from ..recovery import RecoveryError
from . import mqtt as mqtt_module
from . import report as report_module
from .config import load as load_config
from .runtime import Refused, Runtime

LOG = logging.getLogger("ut325f.server")

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

#: What the operations of the meter raise when they do not go through.
FAILURES = (Refused, DeviceError, LinkError, ValueError, RecoveryError)


async def answer(operation, **extra):
    """Run an operation of the runtime and turn the outcome into JSON."""
    try:
        detail = await operation
    except FAILURES as exc:
        return dict({"ok": False, "detail": str(exc)}, **extra)
    return dict({"ok": True, "detail": detail}, **extra)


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
        applied = await runtime.update_config(body or {})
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
        values = body or {}
        return await answer(runtime.change_settings(values), data=values)

    @app.post("/api/device/clock")
    async def api_device_clock(body: dict = None):
        when = time.localtime()
        if body and body.get("timestamp"):
            when = time.localtime(float(body["timestamp"]))
        return await answer(runtime.set_clock(when))

    @app.post("/api/device/recording")
    async def api_device_recording(body: dict = None):
        action = (body or {}).get("action")
        if action not in ("start", "stop"):
            return {"ok": False, "detail": "the action must be 'start' or 'stop'"}
        return await answer(runtime.set_recording(action == "start"))

    @app.get("/api/device/known-state")
    async def api_device_known_state_preview():
        """What the reset to the known state would change."""
        return {"ok": True, "detail": "", "data": runtime.known_state_preview()}

    @app.post("/api/device/known-state")
    async def api_device_known_state(body: dict = None):
        if not (body or {}).get("confirm"):
            return {"ok": False, "detail": "the known state needs a confirmation"}
        try:
            result = await runtime.reset_to_known_state()
        except FAILURES as exc:
            # The reset was sent even when the meter did not answer; the
            # reason says which steps failed.
            return {"ok": False, "detail": str(exc)}
        return {"ok": True, "detail": "the meter is in the known state",
                "data": result.to_dict()}

    # -- the records ----------------------------------------------------

    @app.get("/api/device/records/count")
    async def api_records_count():
        try:
            count = await runtime.record_count()
        except FAILURES as exc:
            return {"ok": False, "detail": str(exc)}
        return {"ok": True, "detail": "%d stored record(s)" % count, "data": count}

    @app.post("/api/device/records/download")
    async def api_records_download(body: dict = None):
        body = body or {}
        try:
            job = runtime.start_download(body.get("format", "csv"), body.get("blocks"))
        except Refused as exc:
            return {"ok": False, "detail": str(exc)}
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
                records, runtime.report_meta(path, records))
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
        if (body or {}).get("confirm") != "ERASE":
            return {"ok": False,
                    "detail": "the erase needs the confirmation 'ERASE'"}
        return await answer(runtime.erase_records())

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
