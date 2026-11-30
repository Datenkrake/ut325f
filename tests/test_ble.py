"""The Bluetooth link: the meter is found by its name, not by its address."""

import pytest

from ut325f.link import ble_link


class FakeBluez:
    """The BlueZ object manager of a meter that advertises itself."""

    def __init__(self, devices):
        self.devices = devices
        self.removed = []

    def GetManagedObjects(self):
        return {
            path: {"org.bluez.Device1": props}
            for path, props in self.devices.items()
        }


def bluez_with_meter(name="UT325F 0000000000", address="AA:BB:CC:DD:EE:FF"):
    return FakeBluez({
        "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF": {
            "Address": address,
            "Name": name,
            "Alias": name,
        },
        "/org/bluez/hci0/dev_11_22_33_44_55_66": {
            "Address": "11:22:33:44:55:66",
            "Name": "Some other device",
            "Alias": "Some other device",
        },
    })


def test_the_meter_is_found_by_its_name():
    session = ble_link.BleSession()
    manager = bluez_with_meter()
    assert session._find_device(manager) == "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF"


def test_a_device_with_another_name_is_not_the_meter():
    session = ble_link.BleSession()
    manager = bluez_with_meter(name="Some other device")
    assert session._find_device(manager) is None


def test_the_address_is_used_when_one_is_configured():
    session = ble_link.BleSession("11:22:33:44:55:66")
    manager = bluez_with_meter()
    assert session._find_device(manager) == "/org/bluez/hci0/dev_11_22_33_44_55_66"


def test_a_wrong_address_finds_nothing():
    session = ble_link.BleSession("00:00:00:00:00:00")
    manager = bluez_with_meter()
    assert session._find_device(manager) is None


def test_no_address_is_hard_coded():
    """Every unit has its own address, so none may be in the source."""
    assert ble_link.DEFAULT_ADDRESS == ""


def test_short_uuid():
    assert ble_link.short_uuid("0000ff02-0000-1000-8000-00805f9b34fb") == "ff02"
    assert ble_link.short_uuid("ff02") == "ff02"
    assert ble_link.short_uuid("ff12") == "ff12"


def test_the_ble_link_refuses_to_write():
    """The GATT write format is unknown, so the link is read only."""
    import asyncio

    link = ble_link.BleLink()
    # The link has to be open, otherwise the refusal to write is not reached.
    link._closed = False

    async def go():
        with pytest.raises(ble_link.LinkError) as info:
            await link.write(b"\x00")
        return str(info.value)

    message = asyncio.run(go())
    assert "read only" in message
