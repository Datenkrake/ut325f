"""The web layer: every endpoint of the API."""

import json

import pytest
from fastapi.testclient import TestClient

from ut325f.app.config import load as load_config
from ut325f.app.server import create_app


@pytest.fixture
def config(tmp_path):
    return load_config(path=str(tmp_path / "config.toml"), env={}, overrides={
        "transport": "simulator",
        "data_dir": str(tmp_path / "data"),
    })


@pytest.fixture
def client(config):
    app = create_app(config)
    with TestClient(app) as test_client:
        yield test_client


def test_the_page_is_served(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "UT325F" in response.text


def test_the_state_has_every_part(client):
    body = client.get("/api/state").json()
    assert "link" in body
    assert "device" in body
    assert "mqtt" in body
    assert "config" in body
    assert body["link"]["state"] in ("connected", "connecting")


def test_the_history_is_served(client):
    body = client.get("/api/history").json()
    assert "t" in body
    assert "ch1" in body


def test_the_link_can_be_disconnected_and_connected(client):
    body = client.post("/api/link/disconnect").json()
    assert body["ok"] is True
    body = client.post("/api/link/connect", json={"transport": "simulator"}).json()
    assert body["ok"] is True
    assert body["data"]["transport"] == "simulator"


def test_an_unknown_transport_is_reported(client):
    body = client.post("/api/link/connect", json={"transport": "carrier pigeon"}).json()
    assert body["ok"] is False
    assert "carrier pigeon" in body["detail"]


def test_the_config_can_be_read_and_written(client):
    body = client.get("/api/config").json()
    assert body["ok"] is True
    assert body["data"]["mqtt"]["prefix"] == "UT325F"

    body = client.put("/api/config", json={"channels": {"labels": ["A", "B", "C", "D"]}}).json()
    assert body["ok"] is True
    body = client.get("/api/config").json()
    assert body["data"]["channels"]["labels"] == ["A", "B", "C", "D"]


def test_the_settings_are_written_and_read_back(client):
    body = client.post("/api/device/settings", json={"interval": 2}).json()
    assert body["ok"] is True, body
    body = client.get("/api/state").json()
    assert body["device"]["settings"]["interval"] == 2


def test_every_setting_is_written(client):
    """All the fields go out - one that does not take must not stop the rest."""
    body = client.post("/api/device/settings", json={
        "hold": True, "bluetooth": False, "auto_power_off": False,
        "interval": 3, "unit": "F"}).json()
    assert body["ok"] is True, body
    settings = client.get("/api/state").json()["device"]["settings"]
    assert settings["hold"] is True
    assert settings["bluetooth"] is False
    assert settings["auto_power_off"] is False
    assert settings["interval"] == 3
    assert settings["unit"] == "F"


def test_a_meter_that_does_not_answer_is_reported_not_a_crash(config):
    """A silent meter must not turn the endpoint into a 500.

    The writes go out anyway - that is the point of them - but the meter
    does not answer, so the app says that the state of the meter is
    unknown.
    """
    from ut325f.app.server import Runtime, create_app
    from ut325f.link.simulator import SimulatorLink, SyntheticMeter

    config.set("link", "command_timeout", 0.5)

    class SilentMeter(SyntheticMeter):
        """A meter that answers nothing."""

        def handle(self, payload):
            return []

    class SilentRuntime(Runtime):
        def make_link(self, transport, address=None):
            return SimulatorLink(meter=SilentMeter(), on_frame=self._on_frame)

    runtime = SilentRuntime(config)
    app = create_app(config, runtime)
    with TestClient(app) as test_client:
        response = test_client.post("/api/device/settings", json={"interval": 4})
        assert response.status_code == 200
        body = response.json()
        assert body["ok"] is False
        assert "0x35" in body["detail"]
        # The state of the meter is unknown now - a stale value would be a lie.
        state = test_client.get("/api/state").json()
        assert state["device"]["settings"] is None


def test_a_link_that_is_gone_is_reported_not_a_crash(config):
    """The link can be torn down while a write is running.

    The endpoint has to answer with the reason instead of letting the
    error escape - the browser would only see an unreadable body.
    """
    from ut325f.app.server import Runtime, create_app
    from ut325f.link.simulator import SimulatorLink, SyntheticMeter

    class SilentRuntime(Runtime):
        def make_link(self, transport, address=None):
            return SimulatorLink(meter=SyntheticMeter(), on_frame=self._on_frame)

    runtime = SilentRuntime(config)
    app = create_app(config, runtime)
    with TestClient(app) as test_client:
        # The port is gone under the write.
        runtime.link._closed = True
        response = test_client.post("/api/device/settings", json={"interval": 4})
        assert response.status_code == 200
        body = response.json()
        assert body["ok"] is False
        assert "not open" in body["detail"]


def test_an_unknown_setting_is_refused(client):
    body = client.post("/api/device/settings", json={"measure_mode": 3}).json()
    assert body["ok"] is False
    assert "measure_mode" in body["detail"]


def test_the_clock_can_be_set(client):
    body = client.post("/api/device/clock", json={}).json()
    assert body["ok"] is True


def test_the_recording_can_be_started_and_stopped(client):
    body = client.post("/api/device/recording", json={"action": "start"}).json()
    assert body["ok"] is True
    body = client.get("/api/state").json()
    assert body["device"]["recording"] is True
    body = client.post("/api/device/recording", json={"action": "stop"}).json()
    assert body["ok"] is True
    body = client.get("/api/state").json()
    assert body["device"]["recording"] is False


def test_an_unknown_recording_action_is_refused(client):
    body = client.post("/api/device/recording", json={"action": "pause"}).json()
    assert body["ok"] is False


def test_the_known_state_needs_a_confirmation(client):
    body = client.post("/api/device/known-state", json={}).json()
    assert body["ok"] is False
    assert "confirmation" in body["detail"]


def test_the_known_state_preview_compares_like_with_like(client):
    """The preview carries the target in the shape of the settings, so a
    field the meter already has is shown as "already", not as a change."""
    data = client.get("/api/device/known-state").json()["data"]
    target, current = data["target"], data["current"]
    assert target["hold"] is False and target["bluetooth"] is True
    if current is not None:
        assert set(target) <= set(current)
        assert type(current["hold"]) is type(target["hold"])


def test_the_known_state_runs(client):
    body = client.post("/api/device/known-state", json={"confirm": True}).json()
    assert body["ok"] is True, body
    assert "before" in body["data"]
    assert "final" in body["data"]


def test_the_record_count_is_served(client):
    body = client.get("/api/device/records/count").json()
    assert body["ok"] is True
    assert body["data"] == 64


def test_the_records_are_downloaded(client):
    body = client.post("/api/device/records/download", json={"format": "csv"}).json()
    assert body["ok"] is True
    job_id = body["data"]["id"]

    import time

    for _ in range(100):
        job = client.get("/api/jobs/%s" % job_id).json()
        if job["state"] != "running":
            break
        time.sleep(0.05)
    assert job["state"] == "done", job
    assert job["records"] == 64

    files = client.get("/api/records").json()
    assert files["ok"] is True
    assert len(files["files"]) == 1
    name = files["files"][0]["name"]
    response = client.get("/api/records/%s" % name)
    assert response.status_code == 200
    assert "index,year,month" in response.text


def test_an_unknown_job_is_a_404(client):
    assert client.get("/api/jobs/nope").status_code == 404


def test_the_report_of_a_recording_is_served(client):
    """The report of a downloaded recording is one HTML file."""
    body = client.post("/api/device/records/download", json={"format": "csv"}).json()
    job_id = body["data"]["id"]

    import time

    for _ in range(100):
        job = client.get("/api/jobs/%s" % job_id).json()
        if job["state"] != "running":
            break
        time.sleep(0.05)
    assert job["state"] == "done", job

    files = client.get("/api/records").json()
    name = files["files"][0]["name"]
    response = client.get("/api/records/%s/report" % name)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "<html" in response.text
    assert "uPlot" in response.text
    # The report is a file of its own when it is downloaded.
    response = client.get("/api/records/%s/report?download=1" % name)
    assert response.status_code == 200
    assert "attachment" in response.headers["content-disposition"]
    assert name + ".html" in response.headers["content-disposition"]


def test_the_report_of_a_json_recording_is_served(client):
    """The JSON files can be reported as well."""
    body = client.post("/api/device/records/download",
                       json={"format": "json"}).json()
    job_id = body["data"]["id"]

    import time

    for _ in range(100):
        job = client.get("/api/jobs/%s" % job_id).json()
        if job["state"] != "running":
            break
        time.sleep(0.05)
    assert job["state"] == "done", job

    files = client.get("/api/records").json()
    name = files["files"][0]["name"]
    assert name.endswith(".json")
    response = client.get("/api/records/%s/report" % name)
    assert response.status_code == 200
    assert "<html" in response.text


def test_the_report_of_a_missing_file_is_a_404(client):
    assert client.get("/api/records/nope.csv/report").status_code == 404


def test_the_report_of_a_file_outside_the_records_is_a_404(client):
    """A name that tries to leave the records directory gets nothing."""
    response = client.get("/api/records/..%2F..%2Fetc%2Fpasswd/report")
    assert response.status_code == 404


def test_the_records_can_be_downloaded_as_html(client):
    """The download writes an HTML file with the same name pattern."""
    body = client.post("/api/device/records/download",
                       json={"format": "html"}).json()
    assert body["ok"] is True
    job_id = body["data"]["id"]

    import time

    for _ in range(100):
        job = client.get("/api/jobs/%s" % job_id).json()
        if job["state"] != "running":
            break
        time.sleep(0.05)
    assert job["state"] == "done", job
    assert job["records"] == 64
    assert job["path"].endswith(".html")

    files = client.get("/api/records").json()
    name = files["files"][0]["name"]
    assert name.endswith(".html")
    response = client.get("/api/records/%s" % name)
    assert response.status_code == 200
    assert "<html" in response.text


def test_an_unknown_download_format_is_refused(client):
    body = client.post("/api/device/records/download",
                       json={"format": "pdf"}).json()
    assert body["ok"] is False
    assert "html" in body["detail"]


def test_a_meter_that_answers_no_download_fails_the_job(config, monkeypatch):
    """A download that gets nothing is an error and writes no file.

    The meter ignores the download command, so the job has to end in the
    error state - and no file may be written, because an empty one would
    look like a download that worked.
    """
    from ut325f import records as records_module
    from ut325f.app.server import Runtime, create_app
    from ut325f.link.simulator import SimulatorLink, SyntheticMeter

    # The download gives up quickly, so the test does not wait for the
    # real timeouts of a meter that never answers.
    monkeypatch.setattr(records_module, "BLOCK_TIMEOUT", 0.2)
    monkeypatch.setattr(records_module, "RETRIES", 2)
    monkeypatch.setattr(records_module, "RETRY_PAUSE", 0.0)

    class SilentMeter(SyntheticMeter):
        """A meter that never answers the download command."""

        def handle(self, payload):
            if payload[0] == 0x32:
                return []
            return super().handle(payload)

    class SilentRuntime(Runtime):
        """A runtime whose simulator meter ignores the download command."""

        def make_link(self, transport, address=None):
            return SimulatorLink(meter=SilentMeter(),
                                 on_frame=self._on_frame)

    runtime = SilentRuntime(config)
    app = create_app(config, runtime)
    with TestClient(app) as test_client:
        body = test_client.post("/api/device/records/download",
                                json={"format": "csv"}).json()
        assert body["ok"] is True
        job_id = body["data"]["id"]

        import time

        job = {}
        for _ in range(600):
            job = test_client.get("/api/jobs/%s" % job_id).json()
            if job["state"] != "running":
                break
            time.sleep(0.05)
        assert job["state"] == "error", job
        assert "0x32" in job["detail"]
        assert job["records"] == 0
        assert job["path"] is None

        # No file was written.
        files = test_client.get("/api/records").json()
        assert files["ok"] is True
        assert files["files"] == []


def test_the_erase_needs_the_confirmation(client):
    body = client.post("/api/device/records/erase", json={}).json()
    assert body["ok"] is False
    body = client.post("/api/device/records/erase", json={"confirm": "erase"}).json()
    assert body["ok"] is False
    body = client.post("/api/device/records/erase", json={"confirm": "ERASE"}).json()
    assert body["ok"] is True
    body = client.get("/api/device/records/count").json()
    assert body["data"] == 0


def test_the_events_are_served(client):
    body = client.get("/api/events").json()
    assert body["ok"] is True
    assert isinstance(body["lines"], list)


def test_the_ble_devices_are_served(client):
    """The scan may fail without a Bluetooth adapter - it must not raise."""
    body = client.get("/api/ble/devices").json()
    assert "ok" in body


def test_the_mqtt_test_reports_the_failure(client):
    """No broker is running in the tests - the button must report it."""
    body = client.post("/api/mqtt/test", json={}).json()
    assert "ok" in body
    assert "detail" in body


def test_the_sse_stream_sends_the_state(client):
    with client.stream("GET", "/api/stream") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        for line in response.iter_lines():
            if line.startswith("data:"):
                payload = json.loads(line[5:].strip())
                assert "link" in payload
                break


def test_the_samples_reach_the_browser(client):
    """The dispatcher must forward the samples to the SSE stream."""
    with client.stream("GET", "/api/stream") as response:
        seen = 0
        for line in response.iter_lines():
            if not line.startswith("event:"):
                continue
            if line.strip() == "event: sample":
                seen += 1
            if seen >= 2:
                break
        assert seen >= 2


def test_the_control_is_refused_over_ble(client):
    """Over Bluetooth the control is not available."""
    runtime = client.app.state.runtime
    runtime.transport = "ble"
    body = client.post("/api/device/settings", json={"interval": 2}).json()
    assert body["ok"] is False
    assert "USB" in body["detail"]
