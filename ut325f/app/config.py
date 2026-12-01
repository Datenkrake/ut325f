"""The configuration of the app.

The configuration comes from three places, each one overriding the previous:

1. ``config.toml`` in the repository root (or the file named by ``--config``),
2. the environment (``UT325F_*``),
3. the command line flags.

The file is read with :mod:`tomllib`, which is part of the standard library.
"""

import os
import tomllib

#: The transports the app can use.
TRANSPORTS = ("usb", "ble", "simulator")

DEFAULTS = {
    "server": {
        "host": "127.0.0.1",
        "port": 8765,
    },
    "link": {
        "transport": "usb",
        "port": "/dev/ttyUSB0",
        "baud": 115200,
        # The address of the meter over Bluetooth.  Every unit has its own,
        # so it is looked up by the name of the meter when it is empty.
        "ble_address": "",
        # Put the meter into the writable target state when the link comes
        # up: the interval of one second, degrees Celsius, HOLD off and the
        # device recording running.
        "enforce_state": True,
        # Set the clock of the meter when the link comes up.
        "sync_clock": True,
        # How often the app tries again when the meter does not answer.
        "retry_seconds": 30,
        # How long a command waits for the meter.  The meter answers a
        # command when the next burst of the measurement stream arrives,
        # and that can take a while - so the wait is generous.
        "command_timeout": 30.0,
    },
    "history": {
        "retention_hours": 24,
        "max_points": 2000,
    },
    "record": {
        # The biggest number of points the chart of a report holds.  The
        # table of the report keeps every record.
        "max_points": 5000,
    },
    "mqtt": {
        "enabled": False,
        "host": "localhost",
        "port": 1883,
        "username": "",
        "password": "",
        "prefix": "UT325F",
        "change": 0.05,
        "heartbeat": 60,
        "min_publish": 10,
    },
    "log": {
        "directory": "data",
        "samples": "samples.csv",
        "events": "app.log",
        "rotate_bytes": 10 * 1024 * 1024,
        "rotate_days": 1,
        "keep": 7,
        "raw_frames": False,
    },
    "channels": {
        "labels": ["CH1", "CH2", "CH3", "CH4"],
        "aux_label": "AUX (unidentified)",
        "aux_visible": False,
    },
}


class Config:
    """The configuration of the app."""

    def __init__(self, data=None, path=None):
        self.data = data if data is not None else _deep_copy(DEFAULTS)
        self.path = path

    # -- access ---------------------------------------------------------

    def get(self, section, option, default=None):
        """One value of the configuration."""
        return self.data.get(section, {}).get(option, default)

    def section(self, name):
        """A whole section of the configuration."""
        return self.data.get(name, {})

    def set(self, section, option, value):
        """Change one value (used by the settings of the web UI)."""
        self.data.setdefault(section, {})[option] = value

    @property
    def data_dir(self):
        """The directory the app writes to."""
        return os.path.abspath(self.get("log", "directory", "data"))

    @property
    def records_dir(self):
        """The directory the downloaded records go to."""
        return os.path.join(self.data_dir, "records")

    def to_dict(self):
        """The configuration as a plain dictionary."""
        return _deep_copy(self.data)

    def summary(self):
        """The configuration without the secrets, for the web UI."""
        out = _deep_copy(self.data)
        mqtt = out.get("mqtt", {})
        if mqtt.get("password"):
            mqtt["password"] = "***"
        return out


def _deep_copy(value):
    if isinstance(value, dict):
        return {key: _deep_copy(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_deep_copy(item) for item in value]
    return value


def _merge(base, extra):
    """Merge a section into the defaults."""
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = value
    return base


def load(path=None, env=None, overrides=None):
    """Load the configuration.

    ``path`` is the ``config.toml``; when it does not exist the defaults are
    used.  ``env`` is the environment (``os.environ``) and ``overrides`` the
    values of the command line flags.
    """
    env = os.environ if env is None else env
    data = _deep_copy(DEFAULTS)

    path = path or "config.toml"
    if os.path.exists(path):
        with open(path, "rb") as fh:
            data = _merge(data, tomllib.load(fh))

    _apply_env(data, env)
    if overrides:
        _apply_overrides(data, overrides)

    return Config(data, path=path if os.path.exists(path) else None)


def _apply_env(data, env):
    """The ``UT325F_*`` environment variables."""
    mapping = {
        "UT325F_HOST": ("server", "host", str),
        "UT325F_PORT": ("server", "port", int),
        "UT325F_TRANSPORT": ("link", "transport", str),
        "UT325F_SERIAL_PORT": ("link", "port", str),
        "UT325F_BLE_ADDRESS": ("link", "ble_address", str),
        "UT325F_DATA_DIR": ("log", "directory", str),
        "UT325F_MQTT_ENABLED": ("mqtt", "enabled", _bool),
        "UT325F_MQTT_HOST": ("mqtt", "host", str),
        "UT325F_MQTT_PORT": ("mqtt", "port", int),
        "UT325F_MQTT_USER": ("mqtt", "username", str),
        "UT325F_MQTT_PASSWORD": ("mqtt", "password", str),
        "UT325F_MQTT_PREFIX": ("mqtt", "prefix", str),
    }
    for name, (section, option, cast) in mapping.items():
        if name in env:
            value = env[name]
            try:
                data.setdefault(section, {})[option] = cast(value)
            except (TypeError, ValueError):
                pass


def _apply_overrides(data, overrides):
    """The command line flags."""
    server = data.setdefault("server", {})
    link = data.setdefault("link", {})
    mqtt = data.setdefault("mqtt", {})
    log = data.setdefault("log", {})

    if overrides.get("host") is not None:
        server["host"] = overrides["host"]
    if overrides.get("port") is not None:
        server["port"] = overrides["port"]
    if overrides.get("transport") is not None:
        link["transport"] = overrides["transport"]
    if overrides.get("serial_port") is not None:
        link["port"] = overrides["serial_port"]
    if overrides.get("ble_address") is not None:
        link["ble_address"] = overrides["ble_address"]
    if overrides.get("data_dir") is not None:
        log["directory"] = overrides["data_dir"]
    if overrides.get("mqtt") is not None:
        mqtt["enabled"] = bool(overrides["mqtt"])
    if overrides.get("mqtt_host") is not None:
        mqtt["host"] = overrides["mqtt_host"]
    if overrides.get("mqtt_port") is not None:
        mqtt["port"] = overrides["mqtt_port"]
    if overrides.get("mqtt_prefix") is not None:
        mqtt["prefix"] = overrides["mqtt_prefix"]


def _bool(value):
    return str(value).strip().lower() in ("1", "true", "yes", "on")
