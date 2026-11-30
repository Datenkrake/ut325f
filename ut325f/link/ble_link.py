"""The meter's Bluetooth LE link: BlueZ over D-Bus.

The meter pushes the same frames over BLE as it does over USB, as
notifications on characteristic ``ff02`` of the vendor service ``ff12``.

``dbus`` and ``gi`` are only available from the system Python (they live in
``/usr/lib/python3/dist-packages``), so they are imported lazily: the core
package stays importable without them.

Only *reading* is implemented.  The meaning of the write characteristics
(``ff01``, ``ff03``..``ff0b``) is unknown, so the link refuses to write -
see the "BLE limits" section of the plan.
"""

import asyncio
import queue
import sys
import threading
import time

from .base import FrameBuffer, Link, LinkError

#: The meter's Bluetooth address is looked up by the name of the meter, so
#: no address of a particular unit is hard coded.
DEFAULT_ADDRESS = ""
DEVICE_NAME_PREFIX = "UT325F"
SERVICE_UUID = "ff12"
NOTIFY_UUID = "ff02"

#: ``dbus`` and ``gi`` are Debian packages, so they live in the system
#: dist-packages - which a virtual environment does not see.
SYSTEM_DIST_PACKAGES = "/usr/lib/python3/dist-packages"


def _import_dbus():
    """Import ``dbus``, reaching into the system dist-packages if needed."""
    try:
        import dbus
        return dbus
    except ImportError:
        if SYSTEM_DIST_PACKAGES not in sys.path:
            sys.path.append(SYSTEM_DIST_PACKAGES)
        try:
            import dbus
        except ImportError as exc:
            raise LinkError(
                "the Bluetooth link needs the 'python3-dbus' and 'python3-gi' "
                "packages of the system (they are in %s): %s"
                % (SYSTEM_DIST_PACKAGES, exc)) from exc
        return dbus


class DeviceUnknown(LinkError):
    """BlueZ does not know the device any more - a scan has to find it again."""


def short_uuid(uuid):
    """The 16-bit part of a Bluetooth UUID.

    BlueZ reports the UUIDs in the 128-bit form
    (``0000ff02-0000-1000-8000-00805f9b34fb``), the protocol notes use the
    short form (``ff02``).
    """
    value = str(uuid).strip().lower()
    if len(value) == 36 and value.endswith("-0000-1000-8000-00805f9b34fb"):
        return value[4:8]
    return value


class BleSession:
    """The BlueZ side of the link, without any asyncio.

    The D-Bus connection and its GLib main loop live in a worker thread; the
    notifications come in through its callback and are handed over in a
    queue.  Both the asyncio link and the command line tools use this.
    """

    def __init__(self, address=DEFAULT_ADDRESS, connect_timeout=30):
        self.address = address
        self.connect_timeout = connect_timeout
        self._chunks = queue.Queue(maxsize=1000)
        self._ready = threading.Event()
        self._failure = None
        self._thread = None
        self._loop = None
        self._stop = threading.Event()
        #: The notify characteristics the session subscribed to.
        self.subscribed = []

    # -- the worker thread ----------------------------------------------

    def start(self):
        """Connect to the meter and subscribe to the frames."""
        self._stop.clear()
        self._ready.clear()
        self._failure = None
        self._thread = threading.Thread(target=self._run, name="ut325f-bluez",
                                        daemon=True)
        self._thread.start()
        # The setup waits for the connect and for the GATT database.
        self._ready.wait(timeout=self.connect_timeout + 45)
        if self._failure is not None:
            raise self._failure

    def stop(self):
        """Disconnect and stop the main loop."""
        self._stop.set()
        try:
            from gi.repository import GLib
        except ImportError:
            return
        loop = self._loop
        if loop is not None:
            try:
                GLib.idle_add(loop.quit)
            except Exception:
                pass
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=5)

    def _run(self):
        try:
            self._setup()
        except Exception as exc:
            self._failure = exc
            self._ready.set()
            return
        self._ready.set()
        try:
            from gi.repository import GLib

            self._loop = GLib.MainLoop()
            self._loop.run()
        except Exception:  # pragma: no cover - only on a broken install
            pass

    def _setup(self):
        dbus = _import_dbus()
        from dbus.mainloop.glib import DBusGMainLoop

        DBusGMainLoop(set_as_default=True)
        bus = dbus.SystemBus()
        manager = dbus.Interface(bus.get_object("org.bluez", "/"),
                                 "org.freedesktop.DBus.ObjectManager")

        device_path = self._find_device(manager)
        if device_path is None:
            raise DeviceUnknown("the device %s is unknown to BlueZ - run a scan"
                                % (self.address or "of the meter"))

        device = bus.get_object("org.bluez", device_path)
        props = dbus.Interface(device, "org.freedesktop.DBus.Properties")

        # A trusted device stays known to BlueZ after a disconnect.  A device
        # that was only seen in a scan is dropped, and the meter advertises
        # only now and then - trusting it keeps it reachable.
        try:
            if not bool(props.Get("org.bluez.Device1", "Trusted")):
                props.Set("org.bluez.Device1", "Trusted", dbus.Boolean(True))
        except Exception:
            pass

        # A dead link has to be dropped first: BlueZ keeps the device in the
        # state "connected" after the meter was switched off, and every
        # request on such a link answers with an ATT error.
        self._drop_link(bus, device, props, device_path)

        try:
            dbus.Interface(device, "org.bluez.Device1").Connect(timeout=20)
        except Exception as exc:
            self._remove_device(bus, device_path)
            raise DeviceUnknown("could not connect to %s: %s"
                                % (self.address, exc)) from exc
        for _ in range(20):
            if self._is_connected(props):
                break
            time.sleep(1)
        else:
            raise LinkError("could not connect to %s" % self.address)

        notify_path = self._find_notify_characteristic(manager, device_path)
        if notify_path is None:
            raise LinkError("the notify characteristic (%s) is missing from the "
                            "GATT database of %s" % (NOTIFY_UUID, self.address))

        bus.add_signal_receiver(
            self._on_changed,
            signal_name="PropertiesChanged",
            dbus_interface="org.freedesktop.DBus.Properties",
            path=notify_path,
        )
        # Subscribing has to go through StartNotify: writing the CCCD
        # directly is rejected with NotPermitted and setting the Notify
        # property fails with UnknownProperty on this BlueZ version.
        dbus.Interface(bus.get_object("org.bluez", notify_path),
                       "org.bluez.GattCharacteristic1").StartNotify()
        self.subscribed.append(self._describe_characteristic(bus, notify_path))

    def _describe_characteristic(self, bus, path):
        """The UUID and the handle of a characteristic."""
        dbus = _import_dbus()

        try:
            props = dbus.Interface(bus.get_object("org.bluez", path),
                                   "org.freedesktop.DBus.Properties").GetAll(
                                       "org.bluez.GattCharacteristic1")
        except Exception:
            return {"uuid": "", "handle": 0}
        try:
            handle = int(props.get("Handle", 0))
        except (TypeError, ValueError):
            handle = 0
        return {"uuid": str(props.get("UUID", "")), "handle": handle}

    def _is_connected(self, props):
        try:
            return bool(props.Get("org.bluez.Device1", "Connected"))
        except Exception:
            return False

    def _drop_link(self, bus, device, props, device_path):
        dbus = _import_dbus()

        try:
            connected = bool(props.Get("org.bluez.Device1", "Connected"))
        except Exception:
            connected = True
        if not connected:
            return
        try:
            dbus.Interface(device, "org.bluez.Device1").Disconnect()
            time.sleep(2)
        except Exception:
            pass
        self._remove_device(bus, device_path)

    def _remove_device(self, bus, device_path):
        dbus = _import_dbus()

        adapter_path = device_path.split("/dev_")[0]
        try:
            dbus.Interface(bus.get_object("org.bluez", adapter_path),
                           "org.bluez.Adapter1").RemoveDevice(device_path)
        except Exception:
            pass

    def _find_device(self, manager):
        """The BlueZ object path of the meter.

        The address is used when one is configured.  Otherwise the meter is
        found by its name - every unit has its own address, so a hard coded
        one would only ever work for the meter it was taken from.
        """
        objects = manager.GetManagedObjects()
        if self.address:
            wanted = self.address.upper()
            for path, interfaces in objects.items():
                if "org.bluez.Device1" not in interfaces:
                    continue
                address = str(interfaces["org.bluez.Device1"].get("Address", "")).upper()
                if address == wanted:
                    return path
            suffix = "DEV_" + self.address.replace(":", "_").upper()
            for path in objects:
                if path.upper().endswith(suffix):
                    return path
            return None

        # No address: the meter is found by the prefix of its name.
        for path, interfaces in objects.items():
            if "org.bluez.Device1" not in interfaces:
                continue
            props = interfaces["org.bluez.Device1"]
            name = str(props.get("Name", "") or props.get("Alias", ""))
            if name.upper().startswith(DEVICE_NAME_PREFIX.upper()):
                return path
        return None

    def _find_notify_characteristic(self, manager, device_path):
        """The characteristic the frames arrive on.

        Right after the connect the GATT database is not there yet - the
        service discovery of the meter needs a moment.
        """
        for _ in range(15):
            objects = manager.GetManagedObjects()
            services = {}
            for path, interfaces in objects.items():
                if "org.bluez.GattService1" in interfaces:
                    services[path] = short_uuid(
                        interfaces["org.bluez.GattService1"].get("UUID", ""))
            vendor_notify = None
            any_notify = None
            for path, interfaces in objects.items():
                if "org.bluez.GattCharacteristic1" not in interfaces:
                    continue
                if not path.startswith(device_path + "/"):
                    continue
                props = interfaces["org.bluez.GattCharacteristic1"]
                uuid = short_uuid(props.get("UUID", ""))
                if uuid == NOTIFY_UUID:
                    return path
                flags = [str(flag).lower() for flag in props.get("Flags", [])]
                if "notify" not in flags:
                    continue
                service = services.get(str(props.get("Service", "")), "")
                if service == SERVICE_UUID:
                    vendor_notify = vendor_notify or path
                any_notify = any_notify or path
            if vendor_notify:
                return vendor_notify
            if any_notify:
                return any_notify
            time.sleep(1)
        return None

    def _on_changed(self, *args, **kwargs):
        """Handle the PropertiesChanged signal of the notify characteristic."""
        for argument in args:
            try:
                if "Value" not in argument:
                    continue
                chunk = bytes(bytearray(int(byte) for byte in argument["Value"]))
            except TypeError:
                continue
            try:
                self._chunks.put_nowait(chunk)
            except queue.Full:
                pass
            return

    # -- the frames -----------------------------------------------------

    def chunks(self, timeout):
        """The next notification, or None when none arrived in time."""
        try:
            return self._chunks.get(timeout=timeout)
        except queue.Empty:
            return None


class BleLink(Link):
    """The Bluetooth LE transport (read only)."""

    transport = "ble"

    def __init__(self, address=DEFAULT_ADDRESS, on_frame=None, on_state=None):
        super().__init__(on_frame=on_frame, on_state=on_state)
        self.address = address
        self._session = None
        self._buffer = FrameBuffer()

    async def _open(self):
        self._session = BleSession(self.address)
        await asyncio.to_thread(self._session.start)
        self._pump = asyncio.create_task(self._pump_chunks(), name="ut325f-ble")

    async def _close(self):
        pump, self._pump = getattr(self, "_pump", None), None
        if pump is not None:
            pump.cancel()
            try:
                await pump
            except asyncio.CancelledError:
                pass
        if self._session is not None:
            await asyncio.to_thread(self._session.stop)
            self._session = None

    async def _write(self, frame):
        raise LinkError(
            "the Bluetooth link is read only - control the meter over USB")

    async def _pump_chunks(self):
        """Move the notifications of the D-Bus thread into the frame queue."""
        session = self._session
        while session is not None:
            chunk = await asyncio.to_thread(session.chunks, 0.5)
            if chunk is None:
                continue
            for frame in self._buffer.feed(chunk):
                self.push_frame(frame)

    def next_frame(self, timeout=1.0):
        """The next frame, for the command line tools (no asyncio)."""
        session = self._session
        if session is None:
            return None
        deadline = time.time() + timeout
        while time.time() < deadline:
            chunk = session.chunks(max(0.0, deadline - time.time()))
            if chunk is None:
                continue
            for frame in self._buffer.feed(chunk):
                return frame
        return None

    def open_sync(self):
        """Open the link without asyncio (for the command line tools)."""
        self._session = BleSession(self.address)
        self._session.start()

    @property
    def session(self):
        """The BlueZ session behind the link."""
        return self._session

    def close_sync(self):
        """Close the link without asyncio."""
        if self._session is not None:
            self._session.stop()
            self._session = None


def scan_devices(prefix=DEVICE_NAME_PREFIX, seconds=10):
    """Find the meters BlueZ knows about.

    Returns a list of ``{"address", "name", "rssi", "paired", "connected"}``
    dictionaries.  The scan runs through ``bluetoothctl``, because the
    BlueZ D-Bus API has no "list the devices in range" call.
    """
    import re
    import subprocess

    device_re = re.compile(r"^Device ([0-9A-Fa-f:]{17}) (.+)$")
    found = {}

    def collect():
        try:
            result = subprocess.run(["bluetoothctl", "devices"],
                                    capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            return
        for line in result.stdout.splitlines():
            match = device_re.match(line.strip())
            if match:
                address, alias = match.groups()
                found[address.upper()] = {"address": address.upper(),
                                          "name": alias.strip()}

    collect()
    if any(item["name"].upper().startswith(prefix.upper())
           for item in found.values()):
        return _describe(found)

    try:
        subprocess.run(["bluetoothctl", "--timeout", str(seconds), "scan", "on"],
                       capture_output=True, text=True, timeout=seconds + 15)
    except (OSError, subprocess.SubprocessError):
        pass
    collect()
    return _describe(found)


def find_meter(prefix=DEVICE_NAME_PREFIX):
    """The address of the first meter that BlueZ knows about.

    This is how the address of the meter is found: every unit has its own,
    so it is looked up rather than configured.
    """
    for device in scan_devices(prefix):
        if device["name"].upper().startswith(prefix.upper()):
            return device["address"]
    return None


def _describe(found):
    """Add the details BlueZ knows about every device."""
    import re
    import subprocess

    out = []
    for address, item in sorted(found.items()):
        entry = {"address": address, "name": item["name"], "rssi": None,
                 "paired": False, "connected": False}
        try:
            result = subprocess.run(["bluetoothctl", "info", address],
                                    capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.SubprocessError):
            out.append(entry)
            continue
        for line in result.stdout.splitlines():
            match = re.match(r"^\s*([A-Za-z ]+):\s*(.*)$", line)
            if not match:
                continue
            key, value = match.group(1).strip(), match.group(2).strip()
            if key == "RSSI":
                try:
                    entry["rssi"] = int(value.split()[0])
                except (ValueError, IndexError):
                    pass
            elif key == "Paired":
                entry["paired"] = value.lower() == "yes"
            elif key == "Connected":
                entry["connected"] = value.lower() == "yes"
        out.append(entry)
    return out
