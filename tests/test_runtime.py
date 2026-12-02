"""The runtime's operations, tested without HTTP.

The routes only translate; the rules (connected, USB only, a download
blocks the erase, what the meter must not get) are behind these methods.
"""

import asyncio
import time

import pytest

from ut325f.app.config import load as load_config
from ut325f.app.runtime import Refused, Runtime
from ut325f.link.simulator import SimulatorLink, SyntheticMeter


class SimRuntime(Runtime):
    def __init__(self, config, meter):
        super().__init__(config)
        self.meter = meter

    def make_link(self, transport, address=None):
        return SimulatorLink(meter=self.meter, period=0.05, on_frame=self._on_frame)


def with_runtime(tmp_path, body, meter=None):
    config = load_config(path=str(tmp_path / "config.toml"), env={}, overrides={
        "transport": "simulator", "data_dir": str(tmp_path / "data")})
    config.set("link", "enforce_state", False)
    meter = meter if meter is not None else SyntheticMeter()

    async def go():
        runtime = SimRuntime(config, meter)
        await runtime.start()
        try:
            return await body(runtime, meter)
        finally:
            await runtime.stop()

    return asyncio.run(go())


def test_the_settings_are_changed_and_the_state_follows(tmp_path):
    async def body(runtime, meter):
        detail = await runtime.change_settings({"interval": 3, "unit": "F"})
        return detail, meter.settings, runtime.device_state()["settings"]

    detail, meter_settings, state = with_runtime(tmp_path, body)
    assert detail == "the settings were changed"
    assert meter_settings["interval"] == 3 and meter_settings["unit"] == 1
    assert state["interval"] == 3 and state["unit"] == "F"


def test_a_value_the_meter_must_not_get_is_refused_before_it_is_sent(tmp_path):
    async def body(runtime, meter):
        with pytest.raises(ValueError):
            await runtime.change_settings({"interval": 0})
        with pytest.raises(Refused):
            await runtime.change_settings({"measure_mode": 1})
        return meter.settings["interval"]

    assert with_runtime(tmp_path, body) == 1


def test_the_control_is_refused_over_bluetooth(tmp_path):
    async def body(runtime, meter):
        runtime.transport = "ble"
        for operation in (runtime.change_settings({"hold": True}),
                          runtime.set_clock(time.localtime()),
                          runtime.set_recording(True),
                          runtime.reset_to_known_state(),
                          runtime.erase_records()):
            with pytest.raises(Refused, match="only available over USB"):
                await operation
        return meter.recording

    assert with_runtime(tmp_path, body) is False


def test_the_erase_waits_for_a_running_download(tmp_path):
    async def body(runtime, meter):
        runtime.busy = lambda: True
        with pytest.raises(Refused, match="download is running"):
            await runtime.erase_records()
        return len(meter.records)

    assert with_runtime(tmp_path, body) == 64
