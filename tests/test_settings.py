"""The settings layout, pinned to the bytes of the hardware.

The settings module is the only place that knows the layout: the device,
the target state, the recovery, the command line tools and the synthetic
meter all go through it.  So the layout is checked here against the bytes
the real meter gave and took (PROTOCOL.md), not against the simulator -
the simulator uses the same module and would agree with any mistake.
"""

import pytest

from ut325f import settings as settings_module
from ut325f.settings import Settings

#: The answer of 0x35 that the hardware gave on 2026-11-30.
HARDWARE_ANSWER = bytes.fromhex("0601000001000000000100000000050101")


def test_the_settings_of_the_hardware_are_decoded():
    settings = Settings.decode(HARDWARE_ANSWER)
    assert settings.hold == 0
    assert settings.bluetooth == 0
    assert settings.auto_power_off == 1
    assert settings.interval == 1
    assert settings_module.MEASURE_MODES[settings.measure_mode] == "max"
    assert settings_module.unit_name(settings.unit) == "C"
    assert settings.difference_mode == 0
    assert settings.mains_frequency == 0


def test_the_answer_is_encoded_back_byte_for_byte():
    """The unknown bytes (offset 1, 14..16) survive the round trip."""
    assert Settings.decode(HARDWARE_ANSWER).encode() == HARDWARE_ANSWER


def test_an_answer_without_a_template_keeps_the_fields():
    settings = Settings(hold=1, bluetooth=1, interval=300, unit=2)
    again = Settings.decode(settings.encode())
    assert (again.hold, again.bluetooth, again.interval, again.unit) == (1, 1, 300, 2)


@pytest.mark.parametrize("field, value, wire", [
    # Written against the hardware (PROTOCOL.md, "Setting ids").
    ("auto_power_off", False, "43 00 08 00 00 00 00 00 00 00 00 00 00 00 00 00"),
    ("interval", 1, "43 00 20 00 00 00 00 00 00 00 00 01 00 00 00 00"),
    ("bluetooth", True, "43 00 04 00 00 01 00 00 00 00 00 00 00 00 00 00"),
    ("unit", "C", "43 00 80 00 00 00 00 00 00 00 00 00 00 00 00 00"),
    ("unit", "F", "43 00 80 00 00 00 00 00 00 00 00 00 00 01 00 00"),
    ("hold", True, "43 00 02 00 01 00 00 00 00 00 00 00 00 00 00 00"),
])
def test_the_writes_are_the_bytes_of_the_hardware(field, value, wire):
    assert settings_module.write_payload(field, value).hex(" ") == wire


@pytest.mark.parametrize("field, value", [
    ("hold", True), ("bluetooth", False), ("auto_power_off", True),
    ("interval", 1), ("interval", 3600), ("unit", "K"), ("unit", 1),
])
def test_a_write_is_read_back_as_the_value_it_sets(field, value):
    payload = settings_module.write_payload(field, value)
    assert settings_module.decode_write(payload) == (
        field, settings_module.encode_value(field, value))


@pytest.mark.parametrize("value", [0, -5, 86401])
def test_an_interval_the_meter_must_not_get_is_refused(value):
    with pytest.raises(ValueError):
        settings_module.write_payload("interval", value)


def test_a_field_without_a_confirmed_id_cannot_be_written():
    for field in settings_module.READ_ONLY_FIELDS:
        with pytest.raises(ValueError):
            settings_module.write_payload(field, 0)
