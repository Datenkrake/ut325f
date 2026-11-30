"""The MQTT publisher: the exact topics, payloads, QoS and retain flags."""

import json

from ut325f.app import mqtt as mqtt_module
from ut325f.link.base import Sample


class FakeClient:
    """A paho client that only records what it is asked to publish."""

    def __init__(self):
        self.published = []
        self.will = None
        self.on_connect = None
        self.on_disconnect = None
        self.credentials = None
        self.connected = False
        self.loop_started = False
        self.disconnected = False
        self.reconnect_delay = None

    def username_pw_set(self, username, password):
        self.credentials = (username, password)

    def will_set(self, topic, payload, qos=0, retain=False):
        self.will = {"topic": topic, "payload": payload, "qos": qos, "retain": retain}

    def reconnect_delay_set(self, min_delay=1, max_delay=120):
        self.reconnect_delay = (min_delay, max_delay)

    def connect_async(self, host, port, keepalive=60):
        self.host = host
        self.port = port
        self.keepalive = keepalive

    def loop_start(self):
        self.loop_started = True

    def loop_stop(self):
        self.loop_started = False

    def disconnect(self):
        self.disconnected = True

    def publish(self, topic, payload, qos=0, retain=False):
        self.published.append({"topic": topic, "payload": payload,
                                "qos": qos, "retain": retain})
        return None

    def topics(self):
        return [item["topic"] for item in self.published]


def make_publisher(**kwargs):
    client = FakeClient()
    options = {"host": "broker.local", "port": 1883, "prefix": "UT325F",
               "change": 0.05, "heartbeat": 60, "min_publish": 0, "client": client}
    options.update(kwargs)
    return mqtt_module.Publisher(**options), client


def test_the_will_is_the_offline_status():
    publisher, client = make_publisher()
    assert client.will == {"topic": "UT325F/status", "payload": "offline",
                            "qos": 1, "retain": True}


def test_the_reconnect_delay_is_capped():
    publisher, client = make_publisher()
    assert client.reconnect_delay == (2, 30)


def test_the_readings_are_published_with_the_documented_payloads():
    publisher, client = make_publisher()
    values, flags = mqtt_module.readings_of(
        Sample(t=0, ch=[21.25, 80.0, 19.0, 21.0], aux=22.75,
               probe=[True, False, True, False]))
    assert publisher.publish(values, flags, unit="C") is True
    published = {item["topic"]: item for item in client.published}
    assert published["UT325F/temperature/state/CH1"]["payload"] == "21.250"
    assert published["UT325F/aux/state/AUX"]["payload"] == "22.750"
    assert published["UT325F/probe/state/CH1"]["payload"] == "1"
    assert published["UT325F/probe/state/CH2"]["payload"] == "0"
    assert published["UT325F/unit/state"]["payload"] == "C"
    for item in client.published:
        assert item["qos"] == 1
        assert item["retain"] is True


def test_the_values_are_published_in_celsius():
    """The meter may be set to °F - MQTT always carries Celsius."""
    publisher, client = make_publisher()
    values, flags = mqtt_module.readings_of(
        Sample(t=0, ch=[212.0, 32.0, 0.0, 0.0], aux=32.0,
               probe=[True] * 4, unit="F"))
    publisher.publish(values, flags, unit="F")
    published = {item["topic"]: item["payload"] for item in client.published}
    assert published["UT325F/temperature/state/CH1"] == "100.000"
    assert published["UT325F/temperature/state/CH2"] == "0.000"
    assert published["UT325F/aux/state/AUX"] == "0.000"
    assert published["UT325F/unit/state"] == "F"


def test_a_value_that_did_not_move_is_not_published():
    publisher, client = make_publisher()
    values = {"temperature/state/CH1": 21.25}
    flags = {"probe/state/CH1": True}
    assert publisher.publish(values, flags) is True
    client.published.clear()
    # The value did not move and the heartbeat is not due yet.
    assert publisher.publish(values, flags) is False
    assert client.published == []


def test_a_value_that_moved_is_published():
    publisher, client = make_publisher()
    publisher.publish({"temperature/state/CH1": 21.25}, {})
    client.published.clear()
    assert publisher.publish({"temperature/state/CH1": 21.50}, {}) is True
    assert client.topics() == ["UT325F/temperature/state/CH1"]


def test_a_probe_flag_that_changed_is_published():
    publisher, client = make_publisher()
    publisher.publish({}, {"probe/state/CH1": True})
    client.published.clear()
    assert publisher.publish({}, {"probe/state/CH1": False}) is True
    assert client.published[0]["payload"] == "0"


def test_the_minimum_interval_is_respected():
    publisher, client = make_publisher(min_publish=10)
    publisher.last_publish = 1e9  # a long time ago
    assert publisher.publish({"temperature/state/CH1": 21.25}, {}) is True
    assert publisher.publish({"temperature/state/CH1": 99.0}, {}) is False


def test_the_heartbeat_publishes_an_unchanged_value():
    publisher, client = make_publisher(heartbeat=0.01, min_publish=0)
    publisher.publish({"temperature/state/CH1": 21.25}, {})
    client.published.clear()
    import time

    time.sleep(0.02)
    assert publisher.publish({"temperature/state/CH1": 21.25}, {}) is True


def test_the_status_is_only_published_when_it_changes():
    publisher, client = make_publisher()
    assert publisher.status("online") is True
    assert publisher.status("online") is False
    assert publisher.status("offline") is True
    assert [item["payload"] for item in client.published] == ["online", "offline"]


def test_the_link_state_is_published_as_json():
    publisher, client = make_publisher()
    assert publisher.link("usb", "connected", 0.4) is True
    assert publisher.link("usb", "connected", 0.4) is False
    payload = json.loads(client.published[0]["payload"])
    assert payload == {"transport": "usb", "state": "connected", "age_s": 0.4}
    assert client.published[0]["topic"] == "UT325F/link/state"


def test_a_broker_failure_does_not_raise():
    class Broken(FakeClient):
        def publish(self, topic, payload, qos=0, retain=False):
            raise OSError("the broker is gone")

    client = Broken()
    publisher = mqtt_module.Publisher(host="broker.local", client=client)
    # The publisher must not raise into the device path.
    publisher.publish({"temperature/state/CH1": 1.0}, {})
    publisher.status("online")
    publisher.link("usb", "connected", 1.0)
    assert publisher.last_error
