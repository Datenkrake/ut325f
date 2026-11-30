"""The app log: a rotating sample CSV and a rotating event log.

Two files are written, both below the configured data directory:

``samples.csv``
    One row per sample: the timestamp, the four channel values, the
    auxiliary value, the four probe flags, the transport and the unit.

``app.log``
    The events of the app: connect, disconnect, the commands that were sent
    and their results, the MQTT state and the errors.

Both files rotate - daily or when they reach the configured size - and the
old files are kept.
"""

import csv
import logging
import logging.handlers
import os
import time

LOG = logging.getLogger("ut325f.app")

#: The columns of the sample CSV.
CSV_COLUMNS = ["timestamp", "ch1", "ch2", "ch3", "ch4", "aux",
               "probe1", "probe2", "probe3", "probe4", "transport", "unit"]


class SampleLog:
    """The rotating sample CSV."""

    def __init__(self, path, rotate_bytes=10 * 1024 * 1024, rotate_days=1, keep=7):
        self.path = path
        self.rotate_bytes = rotate_bytes
        self.rotate_days = rotate_days
        self.keep = keep
        self._handle = None
        self._writer = None
        self._open()

    def _open(self):
        directory = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(directory, exist_ok=True)
        exists = os.path.exists(self.path)
        # newline="" keeps the csv module in charge of the line endings.
        self._handle = open(self.path, "a", newline="", encoding="utf-8")
        self._writer = csv.writer(self._handle)
        if not exists:
            self._writer.writerow(CSV_COLUMNS)
            self._handle.flush()

    def write(self, sample, transport="usb"):
        """Write one sample."""
        self._writer.writerow([
            "%.3f" % sample.t,
            "%.4f" % sample.ch[0],
            "%.4f" % sample.ch[1],
            "%.4f" % sample.ch[2],
            "%.4f" % sample.ch[3],
            "%.4f" % sample.aux,
            "1" if sample.probe[0] else "0",
            "1" if sample.probe[1] else "0",
            "1" if sample.probe[2] else "0",
            "1" if sample.probe[3] else "0",
            transport,
            sample.unit,
        ])
        self._handle.flush()
        self._maybe_rotate()

    def _maybe_rotate(self):
        """Rotate the file when it is too big or too old."""
        try:
            stat = os.stat(self.path)
        except OSError:
            return
        too_big = self.rotate_bytes and stat.st_size >= self.rotate_bytes
        too_old = self.rotate_days and (time.time() - stat.st_mtime) >= self.rotate_days * 86400
        if not (too_big or too_old):
            return
        self._handle.close()
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(stat.st_mtime))
        base, ext = os.path.splitext(self.path)
        try:
            os.replace(self.path, "%s.%s%s" % (base, stamp, ext))
        except OSError:
            pass
        self._open()
        self._prune()

    def _prune(self):
        """Keep only the newest files."""
        base, ext = os.path.splitext(self.path)
        directory = os.path.dirname(os.path.abspath(self.path))
        try:
            names = os.listdir(directory)
        except OSError:
            return
        rotated = []
        for name in names:
            if not name.startswith(os.path.basename(base) + "."):
                continue
            if not name.endswith(ext):
                continue
            rotated.append(name)
        rotated.sort()
        while len(rotated) > self.keep:
            oldest = rotated.pop(0)
            try:
                os.remove(os.path.join(directory, oldest))
            except OSError:
                pass

    def close(self):
        if self._handle is not None:
            self._handle.close()
            self._handle = None


class EventLog:
    """The rotating event log."""

    def __init__(self, path, rotate_bytes=10 * 1024 * 1024, rotate_days=1, keep=7):
        self.path = path
        directory = os.path.dirname(os.path.abspath(path))
        os.makedirs(directory, exist_ok=True)
        self._handler = logging.handlers.RotatingFileHandler(
            path, maxBytes=rotate_bytes or 0, backupCount=keep)
        self._handler.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)s %(name)s: %(message)s"))
        self._logger = logging.getLogger("ut325f.events.file")
        self._logger.setLevel(logging.INFO)
        self._logger.propagate = False
        for handler in list(self._logger.handlers):
            self._logger.removeHandler(handler)
        self._logger.addHandler(self._handler)

    def log(self, level, message, **fields):
        """Write one event."""
        if fields:
            extra = " ".join("%s=%s" % item for item in fields.items())
            message = "%s (%s)" % (message, extra)
        self._logger.log(getattr(logging, level.upper(), logging.INFO), message)

    def tail(self, lines=100):
        """The last lines of the event log."""
        try:
            with open(self.path, encoding="utf-8", errors="replace") as fh:
                return fh.read().splitlines()[-lines:]
        except OSError:
            return []

    def close(self):
        for handler in list(self._logger.handlers):
            self._logger.removeHandler(handler)
            handler.close()


class RawCapture:
    """The optional capture of the raw frames, for debugging."""

    def __init__(self, path):
        self.path = path
        self._handle = None

    def write(self, raw):
        if self._handle is None:
            os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
            self._handle = open(self.path, "ab")
        self._handle.write(raw)

    def close(self):
        if self._handle is not None:
            self._handle.close()
            self._handle = None


def setup_logging(directory, level=logging.INFO):
    """Send the app's log messages to the console."""
    root = logging.getLogger()
    root.setLevel(level)
    if not root.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root.addHandler(handler)
