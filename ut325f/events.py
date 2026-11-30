"""The event bus: how the parts of the app talk to each other.

The device layer produces samples and state changes, the web layer publishes
them over SSE and to MQTT, and the app log writes them down.  All of them
hang off this bus, so the order of the events is the same everywhere.

The bus is a plain callback list: the subscribers are called in the order
they registered, and an exception in one of them never stops the others.
"""

import logging

LOG = logging.getLogger("ut325f.events")


class Event:
    """One event of the bus."""

    __slots__ = ("kind", "data", "at")

    def __init__(self, kind, data=None, at=None):
        self.kind = kind
        self.data = data if data is not None else {}
        self.at = at

    def __repr__(self):
        return "<Event %s %r>" % (self.kind, self.data)


class EventBus:
    """A tiny publish/subscribe bus."""

    def __init__(self):
        self._subscribers = []

    def subscribe(self, callback):
        """Register a callback; it is called with every :class:`Event`."""
        self._subscribers.append(callback)
        return callback

    def unsubscribe(self, callback):
        """Remove a callback."""
        if callback in self._subscribers:
            self._subscribers.remove(callback)

    def publish(self, kind, data=None, at=None):
        """Publish an event to every subscriber."""
        event = Event(kind, data, at)
        for callback in list(self._subscribers):
            try:
                callback(event)
            except Exception:
                LOG.exception("the subscriber of the event %s failed", kind)
        return event
