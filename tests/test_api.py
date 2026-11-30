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
