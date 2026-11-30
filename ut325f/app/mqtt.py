"""Publishing the meter's readings to MQTT.

This is the publisher of the k3s stack, ported over - the topic layout and
the payload format are kept exactly, so the Home Assistant entities and the
Grafana dashboard keep working:

    UT325F/temperature/state/CH1   a channel temperature in degrees Celsius
    UT325F/aux/state/AUX           the auxiliary value in degrees Celsius
    UT325F/probe/state/CH1..CH4    1 when a thermocouple is attached
    UT325F/unit/state              the unit the meter is set to
    UT325F/link/state              the link state (new)
    UT325F/status                  online while frames flow, offline otherwise

The values are always published in Celsius, whatever unit the meter is set
to - the meter publishes its own unit separately, so a consumer knows which
unit the display shows.

Publishing is off until it is switched on explicitly, and a broker that is
not reachable never affects the rest of the app.
"""

import json
import logging
import os
import time

LOG = logging.getLogger("ut325f.mqtt")

try:
    import paho.mqtt.client as mqtt
except ImportError:  # pragma: no cover - paho is an optional dependency
    mqtt = None


def make_client(client_id):
    """A paho client that works with paho 1.x and with paho 2.x."""
    if mqtt is None:
        raise RuntimeError("paho-mqtt is not installed")
    if hasattr(mqtt, "CallbackAPIVersion"):
        return mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
    return mqtt.Client(client_id=client_id)


class Publisher:
    """Publishes the readings, with change detection and a heartbeat."""

    def __init__(self, host, port=1883, username=None, password=None,
                 prefix="UT325F", change=0.05, heartbeat=60, min_publish=10,
                 client=None, client_id=None):
        self.host = host
        self.port = port
        self.prefix = prefix
        self.change = change
        self.heartbeat = heartbeat
        self.min_publish = min_publish
        self.last_values = None
        self.last_flags = None
        self.last_unit = None
        self.last_publish = 0.0
        self.status_state = None
        self.link_state = None
        self.connected = False
        self.last_error = None
        self.client = client if client is not None else make_client(
            client_id or "ut325f-web-%d" % os.getpid())
        if username:
            self.client.username_pw_set(username, password)
        self.client.will_set("%s/status" % prefix, "offline", qos=1, retain=True)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.reconnect_delay_set(min_delay=2, max_delay=30)

    # -- the connection --------------------------------------------------

    def start(self):
        """Connect to the broker and start the network loop."""
        try:
            self.client.connect_async(self.host, self.port, keepalive=60)
            self.client.loop_start()
        except Exception as exc:
            self.last_error = str(exc)
            LOG.warning("could not start the MQTT client: %s", exc)

    def _on_connect(self, client, userdata, flags, rc, *args):
        # paho 1.x passes the return code, paho 2.x a reason code object.
        code = int(getattr(rc, "value", rc))
        self.connected = code == 0
        if code == 0:
            self.last_error = None
            LOG.info("connected to the MQTT broker %s:%s", self.host, self.port)
        else:
            self.last_error = "the broker refused the connection (rc=%s)" % code
            LOG.error("the MQTT broker %s:%s refused the connection (rc=%s)",
                      self.host, self.port, code)

    def _on_disconnect(self, client, userdata, *args, **kwargs):
        self.connected = False
        LOG.info("lost the connection to the MQTT broker")

    def stop(self):
        """Publish the offline status and disconnect."""
        try:
            self.status("offline")
            # The disconnect has to come first: paho's network thread only
            # leaves its loop when the disconnect is queued, and loop_stop()
            # waits for that thread.
            self.client.disconnect()
            self.client.loop_stop()
        except Exception:
            pass
        self.connected = False

    # -- the topics ------------------------------------------------------

    def topic(self, name):
        """The full topic of a name below the prefix."""
        return "%s/%s" % (self.prefix, name)

    def _publish(self, topic, payload, retain=True):
        try:
            self.client.publish(topic, payload, qos=1, retain=retain)
        except Exception as exc:
            self.last_error = str(exc)
            LOG.warning("could not publish to %s: %s", topic, exc)

    # -- the readings ----------------------------------------------------

    def publish(self, values, flags, unit=None):
        """Publish the reading, but only when it moved or the heartbeat is due.

        The values are the temperatures and the auxiliary value, the flags the
        probe states - a flag always counts as a change, a value only when it
        moved by more than the threshold.
        """
        now = time.time()
        if now - self.last_publish < self.min_publish:
            return False
        first = self.last_values is None
        moved = first or any(
            abs(value - (self.last_values or {}).get(topic, value)) > self.change
            for topic, value in values.items()
        )
        changed = first or any(
            flag != (self.last_flags or {}).get(topic)
            for topic, flag in flags.items()
        )
        unit_changed = unit is not None and unit != self.last_unit
        if not moved and not changed and not unit_changed \
                and now - self.last_publish < self.heartbeat:
            return False
        for topic, value in values.items():
            self._publish(self.topic(topic), "%.3f" % value)
        for topic, flag in flags.items():
            self._publish(self.topic(topic), "1" if flag else "0")
        if unit is not None:
            self._publish(self.topic("unit/state"), unit)
        self.last_values = dict(values)
        self.last_flags = dict(flags)
        self.last_unit = unit
        self.last_publish = now
        return True

    def status(self, state):
        """Publish the online state - only when it changes."""
        if state == self.status_state:
            return False
        self.status_state = state
        self._publish(self.topic("status"), state)
        return True

    def link(self, transport, state, age_s=None):
        """Publish the link state - only when it changes."""
        payload = {"transport": transport, "state": state, "age_s": age_s}
        if payload == self.link_state:
            return False
        self.link_state = payload
        self._publish(self.topic("link/state"), json.dumps(payload))
        return True

    def to_dict(self):
        """The state of the publisher, for the web UI."""
        return {
            "host": self.host,
            "port": self.port,
            "prefix": self.prefix,
            "connected": self.connected,
            "status": self.status_state,
            "error": self.last_error,
            "last_publish": self.last_publish,
        }


def readings_of(sample, unit=None):
    """The MQTT values and probe flags of one sample, in degrees Celsius."""
    from ..settings import to_celsius

    unit = unit or sample.unit
    values = {}
    flags = {}
    for index, value in enumerate(sample.ch, start=1):
        values["temperature/state/CH%d" % index] = to_celsius(value, unit)
    values["aux/state/AUX"] = to_celsius(sample.aux, unit)
    for index, flag in enumerate(sample.probe, start=1):
        flags["probe/state/CH%d" % index] = flag
    return values, flags
