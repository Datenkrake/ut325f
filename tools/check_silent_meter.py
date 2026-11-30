#!/usr/bin/env python3
"""The meter that does not answer: the state the reset is meant to fix.

This runs the app against a meter that ignores every command - no answers,
no frames - and presses the reset button.  The reset has to go out anyway,
because that is the only thing that can bring such a meter back.

Usage:
    python3 tools/check_silent_meter.py
"""
import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f import protocol as proto
from ut325f.app.config import load as load_config
from ut325f.app.server import Runtime, create_app
from ut325f.link.simulator import SimulatorLink

BASE = "http://127.0.0.1:8768"


def post(path, payload):
    """POST to the app and return the answer."""
    request = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST")
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.loads(response.read())


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=30) as response:
        return json.loads(response.read())


class SilentMeter:
    """A meter that ignores every command and pushes no frames."""

    def __init__(self):
        self.sent = []

    def handle(self, payload):
        self.sent.append(payload)
        return []

    def frame(self, now=None):
        return None


def main():
    from fastapi.testclient import TestClient

    config = load_config(path="config.toml", env={},
                         overrides={"transport": "simulator",
                                    "data_dir": "/tmp/kilo/ut325f-silent"})
    runtime = Runtime(config)
    meter = SilentMeter()

    original = SimulatorLink

    def make_link(*args, **kwargs):
        link = original(*args, **kwargs)
        link.meter = meter
        return link

    import ut325f.app.server as server_module

    server_module.SimulatorLink = make_link
    app = create_app(config, runtime=runtime)

    with TestClient(app) as client:
        print("=== the link on a silent meter ===")
        state = client.get("/api/state").json()
        print("  link:", state["link"])

        print("\n=== the reset button ===")
        result = client.post("/api/device/known-state", json={"confirm": True}).json()
        print("  ok:", result["ok"])
        print("  detail:", result["detail"])
        commands = [payload[0] for payload in meter.sent]
        print("  the commands that went out:", [hex(c) for c in commands])
        assert proto.CMD_RESET_SETTINGS in commands, "the reset was not sent!"
        assert proto.CMD_SET_SETTING in commands, "the settings were not written!"
        print("\n  the reset was sent even though the meter answered nothing.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
