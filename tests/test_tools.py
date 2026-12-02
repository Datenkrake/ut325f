"""The command line tools, end to end, against a synthetic meter on a pty.

The meter behind the pty is the same :class:`SyntheticMeter` the rest of the
tests use, so the tools are checked against the same behaviour as the app.
"""

import os
import pty
import subprocess
import sys
import threading
import time
import tty

import pytest

from ut325f import protocol as proto
from ut325f.link.base import FrameBuffer
from ut325f.link.simulator import SyntheticMeter

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class PtyMeter:
    """A :class:`SyntheticMeter` behind a pty: it streams and answers."""

    def __init__(self, meter):
        self.meter = meter
        self.master, self.slave = pty.openpty()
        tty.setraw(self.master)
        tty.setraw(self.slave)
        os.set_blocking(self.master, False)
        self.port = os.ttyname(self.slave)
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        buffer = FrameBuffer()
        last = 0.0
        while not self.stop.is_set():
            if time.time() - last > 0.2:
                last = time.time()
                self._write(self.meter.frame())
            try:
                chunk = os.read(self.master, 4096)
            except (BlockingIOError, OSError):
                time.sleep(0.01)
                continue
            for frame in buffer.feed(chunk):
                for answer in self.meter.handle(proto.frame_body(frame)):
                    self._write(proto.build_frame(answer))

    def _write(self, data):
        try:
            os.write(self.master, data)
        except OSError:
            pass

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join(2.0)
        os.close(self.master)
        os.close(self.slave)


@pytest.fixture
def meter():
    synthetic = SyntheticMeter(records=40)
    synthetic.settings["interval"] = 5
    synthetic.settings["auto_power_off"] = 1
    with PtyMeter(synthetic) as pty_meter:
        yield pty_meter


def tool(name, *args, timeout=60):
    proc = subprocess.run([sys.executable, os.path.join(REPO, name), *args],
                          capture_output=True, text=True, timeout=timeout)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return proc.stdout


def test_the_live_stream(meter):
    out = tool("unit325f.py", "--port", meter.port, "--seconds", "2")
    lines = [line for line in out.splitlines() if line.startswith("T1")]
    assert len(lines) >= 5, out


def test_the_records_are_downloaded(meter, tmp_path):
    out_file = tmp_path / "records.csv"
    out = tool("unit325f_records.py", "--port", meter.port, "-o", str(out_file))
    assert "stored records: 40" in out
    rows = out_file.read_text().splitlines()
    assert rows[0].startswith("index,year,month")
    # The last block is padded by the meter; only the 40 records are kept.
    assert len(rows) == 41
    assert rows[1].split(",")[1] == "2026"


def test_the_control_tool_reads_the_meter(meter):
    assert "UT325F SIM" in tool("unit325f_ctl.py", "--port", meter.port, "info")
    assert "stored records: 40" in tool("unit325f_ctl.py", "--port", meter.port, "count")
    out = tool("unit325f_ctl.py", "--port", meter.port, "settings")
    assert "interval" in out and "= 5" in out


def test_the_control_tool_writes_the_interval(meter):
    tool("unit325f_ctl.py", "--port", meter.port, "interval", "2")
    assert meter.meter.settings["interval"] == 2


def test_the_control_tool_refuses_an_interval_of_zero(meter):
    proc = subprocess.run([sys.executable, os.path.join(REPO, "unit325f_ctl.py"),
                           "--port", meter.port, "interval", "0"],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode != 0
    assert "at least one second" in proc.stderr
    assert meter.meter.settings["interval"] == 5


def test_the_recovery_tool_brings_the_known_state(meter):
    out = tool("unit325f_recover.py", "--port", meter.port, "--seconds", "1")
    settings = meter.meter.settings
    assert settings["interval"] == 1
    assert settings["auto_power_off"] == 0
    assert settings["bluetooth"] == 1
    assert meter.meter.recording is True
    assert "live frames:" in out
