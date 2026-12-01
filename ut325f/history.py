"""The history: a ring buffer of the samples of the last 24 hours.

The graph asks for a window of the history when it loads and then follows
the live samples.  A long window would mean tens of thousands of points, so
the server decimates the series down to a couple of thousand points per
series before they go to the browser.

The decimation keeps the extremes of every bucket: a short spike between two
samples would otherwise disappear.  It is the same decimation the report of
a recording uses (`ut325f/app/report.py`), so both draw the same spikes.
"""

import time
from collections import deque

#: How long the history keeps the samples.
RETENTION_SECONDS = 24 * 60 * 60
#: The biggest number of points a series may have when it goes to the browser.
MAX_POINTS = 2000


class History:
    """A ring buffer of the samples of the last hours."""

    def __init__(self, retention=RETENTION_SECONDS, max_points=MAX_POINTS):
        self.retention = retention
        self.max_points = max_points
        self._samples = deque()

    def add(self, sample):
        """Add a sample and drop the ones that fell out of the window."""
        self._samples.append(sample)
        cutoff = time.time() - self.retention
        while self._samples and self._samples[0].t < cutoff:
            self._samples.popleft()

    def clear(self):
        """Drop every sample."""
        self._samples.clear()

    def __len__(self):
        return len(self._samples)

    @property
    def samples(self):
        """The samples of the buffer, oldest first."""
        return list(self._samples)

    def window(self, since=None, until=None):
        """The samples of a time window."""
        out = []
        for sample in self._samples:
            if since is not None and sample.t < since:
                continue
            if until is not None and sample.t > until:
                continue
            out.append(sample)
        return out

    def series(self, since=None, until=None, max_points=None):
        """The decimated series of a time window.

        Returns a dictionary with the timestamps and the five series (the
        four channels and the auxiliary value).
        """
        max_points = self.max_points if max_points is None else max_points
        samples = self.window(since, until)
        count = len(samples)
        times = [sample.t for sample in samples]
        channels = [[sample.ch[i] for sample in samples] for i in range(4)]
        aux = [sample.aux for sample in samples]

        if count > max_points:
            buckets = max(1, max_points // 4)
            times, series, _indices = decimate_series(times, channels + [aux],
                                                      buckets)
            channels, aux = series[:4], series[4]

        return {
            "t": times,
            "ch1": channels[0] if channels else [],
            "ch2": channels[1] if len(channels) > 1 else [],
            "ch3": channels[2] if len(channels) > 2 else [],
            "ch4": channels[3] if len(channels) > 3 else [],
            "aux": aux,
            "count": count,
            "decimated": count > max_points,
        }

    def latest(self):
        """The newest sample, or None."""
        return self._samples[-1] if self._samples else None


def decimate_series(times, series, buckets):
    """Reduce the series to ``buckets`` buckets.

    ``series`` is a list of sequences that are as long as ``times``.  Every
    bucket contributes its first and its last point plus the extreme of
    every series, so a spike stays visible.  The result is sorted by time.

    Returns the reduced times, the reduced series and the indices of the
    kept points - the indices tell which of the original points are in the
    result, which is what the report needs to keep the gaps of a recording.
    """
    count = len(times)
    if count == 0 or buckets <= 0:
        return [], [], []
    size = count / float(buckets)

    kept = []
    for index in range(buckets):
        start = int(index * size)
        stop = int((index + 1) * size)
        if stop <= start:
            continue
        stop = min(stop, count)
        bucket_times = times[start:stop]
        if not bucket_times:
            continue
        picks = {0, len(bucket_times) - 1}
        for values in series:
            values = values[start:stop]
            # A value that is not a number does not take part in the
            # extremes - it must not decide where the spike is.
            numbers = [(offset, value) for offset, value in enumerate(values)
                       if value is not None]
            if not numbers:
                continue
            low = min(numbers, key=lambda item: item[1])[0]
            high = max(numbers, key=lambda item: item[1])[0]
            picks.add(low)
            picks.add(high)
        for offset in sorted(picks):
            kept.append(start + offset)

    kept_times = [times[i] for i in kept]
    kept_series = [[values[i] for i in kept] for values in series]
    return kept_times, kept_series, kept
