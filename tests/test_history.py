"""The history: the ring buffer and the decimation."""

import time

import pytest

from ut325f.history import History
from ut325f.link.base import Sample


def make_sample(index, value=None):
    return Sample(t=time.time() + index,
                  ch=[value if value is not None else float(index)] * 4,
                  aux=float(index) / 2,
                  probe=[True, False, False, False],
                  unit="C")


def test_a_sample_is_kept():
    history = History()
    history.add(make_sample(0))
    assert len(history) == 1
    assert history.latest().ch[0] == 0.0


def test_the_old_samples_are_evicted():
    history = History(retention=10)
    history.add(make_sample(-100))
    history.add(make_sample(0))
    assert len(history) == 1


def test_the_window_selects_the_samples():
    history = History()
    now = time.time()
    history.add(Sample(t=now - 60, ch=[1] * 4, aux=1, probe=[1] * 4))
    history.add(Sample(t=now - 10, ch=[2] * 4, aux=2, probe=[1] * 4))
    history.add(Sample(t=now, ch=[3] * 4, aux=3, probe=[1] * 4))
    assert len(history.window(since=now - 30)) == 2
    assert len(history.window(until=now - 30)) == 1


def test_the_series_have_the_documented_columns():
    history = History()
    for i in range(5):
        history.add(make_sample(i))
    series = history.series()
    for key in ("t", "ch1", "ch2", "ch3", "ch4", "aux"):
        assert key in series
    assert len(series["t"]) == 5
    assert series["ch1"] == [0.0, 1.0, 2.0, 3.0, 4.0]
    assert series["aux"] == [0.0, 0.5, 1.0, 1.5, 2.0]


def test_the_decimation_bounds_the_number_of_points():
    history = History()
    for i in range(10000):
        history.add(make_sample(i))
    series = history.series(max_points=200)
    assert series["decimated"] is True
    assert len(series["t"]) <= 200
    assert len(series["ch1"]) == len(series["t"])
    # The first and the last sample must survive the decimation.
    assert series["ch1"][0] == pytest.approx(0.0)
    assert series["ch1"][-1] == pytest.approx(9999.0)


def test_the_decimation_keeps_a_spike():
    history = History()
    for i in range(1000):
        value = 100.0 if i == 500 else 0.0
        history.add(make_sample(i, value))
    series = history.series(max_points=100)
    assert max(series["ch1"]) == pytest.approx(100.0)


def test_an_empty_history_gives_an_empty_series():
    series = History().series()
    assert series["t"] == []
    assert series["count"] == 0
