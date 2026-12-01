"""The report of a recording: one self-contained HTML file.

The **Device Recording** the app downloads (`data/records/*.csv`,
`*.json`) is a list of rows.  This module turns such a file into a single
HTML document with the plot of the four channels and the table of the
records - a file that opens without a network connection and without any
other file next to it.

The document is built from the templates in `static/` (`report.html`,
`report.css`, `report.js`); the generator inlines them together with the
vendored uPlot and the data, so nothing is left to load.

Two things about the data are not obvious and are handled here:

- the **year** of the records is the year byte the meter was given, and the
  meter keeps it verbatim.  When the app wrote a wrong byte, every record
  of the file carries the wrong year; the report corrects it against the
  time of the file and says so in its header - a wrong guess stays visible
  instead of being hidden.
- the **gaps**: where the meter did not measure, the line is broken
  instead of being drawn straight over the hole.

The module uses the standard library only - it is a document builder, not
a part of the web layer.
"""

import bisect
import csv
import json
import math
import os
import re
import time
from collections import Counter

from ..history import decimate_series

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
VENDOR_DIR = os.path.join(STATIC_DIR, "vendor")

#: The biggest number of points the chart of a report holds.  A download of
#: a whole meter is 80000 records, and that many points in a browser is
#: slow - the chart is decimated to this many, the table keeps every row.
MAX_POINTS = 5000

#: How many rows of the table the browser shows at once.
PAGE_SIZE = 500

#: The unit the values of the report are in.
DEFAULT_UNIT = "°C"

#: The labels of the channels, when the app does not know better.
DEFAULT_LABELS = ["CH1", "CH2", "CH3", "CH4"]


# ----------------------------------------------------------------- loading


def load_records(path):
    """The records of a downloaded file.

    The file is either the CSV or the JSON the app writes.  Both are
    turned into the same list of dictionaries, so the report does not have
    to know where the records came from.
    """
    if os.path.basename(path).lower().endswith(".json"):
        return _load_json(path)
    return _load_csv(path)


def _load_csv(path):
    """The records of a CSV file."""
    records = []
    with open(path, newline="") as fh:
        for row in csv.DictReader(fh):
            types = (row.get("tc_types") or "").split("/")
            types = [item.strip() for item in types]
            records.append({
                "index": _int(row.get("index")),
                "year": _int(row.get("year")),
                "month": _int(row.get("month")),
                "day": _int(row.get("day")),
                "hour": _int(row.get("hour")),
                "minute": _int(row.get("minute")),
                "second": _int(row.get("second")),
                "ch1": _float(row.get("ch1")),
                "ch2": _float(row.get("ch2")),
                "ch3": _float(row.get("ch3")),
                "ch4": _float(row.get("ch4")),
                "tc_type": (types + ["?"] * 4)[:4],
                "checksum_ok": (row.get("checksum") or "").strip().lower() == "ok",
            })
    return records


def _load_json(path):
    """The records of a JSON file."""
    with open(path) as fh:
        raw = json.load(fh)
    records = []
    for item in raw:
        types = list(item.get("tc_type") or [])
        records.append({
            "index": _int(item.get("index")),
            "year": _int(item.get("year")),
            "month": _int(item.get("month")),
            "day": _int(item.get("day")),
            "hour": _int(item.get("hour")),
            "minute": _int(item.get("minute")),
            "second": _int(item.get("second")),
            "ch1": _float(item.get("ch1")),
            "ch2": _float(item.get("ch2")),
            "ch3": _float(item.get("ch3")),
            "ch4": _float(item.get("ch4")),
            "tc_type": (types + ["?"] * 4)[:4],
            "checksum_ok": bool(item.get("checksum_ok")),
        })
    return records


def _int(value):
    """A value as an integer, or None when it is not one."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _float(value):
    """A value as a float, or None when it is not one.

    A value that is not a finite number is no value at all - it would
    break the JSON of the report.
    """
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


# ------------------------------------------------------------------- times


def record_times(records, reference):
    """The epoch seconds of the records and the notes about them.

    ``reference`` is the time the file was written (its mtime) or the time
    of the download.  The app sets the meter to the host's local time, so
    the meter's clock *is* the local time and `time.mktime` is the right
    conversion.

    The notes are what had to be corrected, and they end up in the header
    of the report:

    - the **year**: the meter keeps the year byte it was given.  When it
      was given a wrong one, every record of the file carries the wrong
      year.  A difference of more than one year against the reference is
      corrected by a constant - more than one year, because a file that
      holds the records of the turn of the year is not wrong.
    - the **gaps**: where the meter did not measure, the line is broken.
    - **backwards steps**: a record that is not later than the one before
      it is kept, but it is a sign of a clock that was set in between.
    """
    notes = []
    stamps = [_stamp(record) for record in records]
    if not stamps:
        return [], notes

    correction = 0
    reference_year = time.localtime(reference).tm_year
    record_year = _common_year(stamps)
    if record_year is not None and abs(record_year - reference_year) > 1:
        correction = reference_year - record_year
        notes.append(
            "the year of the records (%d) was corrected to %d - the meter "
            "keeps the year byte it was given" % (record_year, reference_year))

    times = []
    for stamp in stamps:
        times.append(_epoch(stamp, correction))

    gaps = find_gaps(times)
    if gaps:
        notes.append("%d gap(s) in the recording - the line is broken there, "
                     "the meter was not measuring" % len(gaps))
    backwards = [index for index in range(1, len(times))
                 if times[index] is not None and times[index - 1] is not None
                 and times[index] <= times[index - 1]]
    if backwards:
        notes.append("%d record(s) are not later than the one before - the "
                     "clock of the meter was set in between" % len(backwards))
    return times, notes


def find_gaps(times):
    """The indices of the records that follow a gap.

    A gap is a distance between two records that is much bigger than the
    sampling interval of the recording - the meter was not measuring then.
    The line of the chart is broken there instead of being drawn over the
    hole.
    """
    interval = sampling_interval(times)
    if interval <= 0:
        return []
    threshold = max(interval * 2.5, interval + 1)
    gaps = []
    for index in range(1, len(times)):
        before, after = times[index - 1], times[index]
        if before is None or after is None:
            continue
        if after - before > threshold:
            gaps.append(index)
    return gaps


def sampling_interval(times):
    """The typical distance between two records, in seconds.

    The median of the distances is used: it is the one value that does not
    change when a few records are missing.
    """
    diffs = sorted(after - before for before, after in zip(times, times[1:],
                                                           strict=False)
                   if before is not None and after is not None and after > before)
    if not diffs:
        return 0.0
    return float(diffs[len(diffs) // 2])


def _stamp(record):
    """The timestamp of a record as a tuple."""
    return (record.get("year"), record.get("month"), record.get("day"),
            record.get("hour"), record.get("minute"), record.get("second"))


def _common_year(stamps):
    """The year most of the records carry."""
    years = [stamp[0] for stamp in stamps if stamp[0] is not None]
    if not years:
        return None
    return Counter(years).most_common(1)[0][0]


def _epoch(stamp, correction=0):
    """A timestamp as epoch seconds, or None when it cannot be one."""
    year, month, day, hour, minute, second = stamp
    if None in (year, month, day, hour, minute, second):
        return None
    try:
        return time.mktime((year + correction, month, day, hour, minute,
                            second, 0, 0, -1))
    except (ValueError, OverflowError, OSError):
        return None


def _meter_time(record):
    """The time of a record as the meter wrote it."""
    return "%04d-%02d-%02d %02d:%02d:%02d" % (
        record.get("year") or 0, record.get("month") or 0,
        record.get("day") or 0, record.get("hour") or 0,
        record.get("minute") or 0, record.get("second") or 0)


# ------------------------------------------------------------------ report


def build_report(records, meta):
    """The report of a recording as one HTML file.

    ``meta`` carries what the header shows:

    - ``file``: the name of the file the records came from,
    - ``count``: the number of the records,
    - ``span``: the time the recording covers,
    - ``meter`` and ``firmware``: what the app knows about the meter,
    - ``labels``: the labels of the four channels,
    - ``unit``: the unit of the values,
    - ``checksum``: the verdict about the checksums,
    - ``notes``: what had to be corrected,
    - ``reference``: the time of the file, used to correct the year.
    """
    meta = dict(meta or {})
    reference = meta.get("reference")
    if reference is None:
        reference = time.time()

    times, notes = record_times(records, reference)
    for note in meta.get("notes") or []:
        if note not in notes:
            notes.append(note)

    labels = list(meta.get("labels") or DEFAULT_LABELS)[:4]
    while len(labels) < 4:
        labels.append(DEFAULT_LABELS[len(labels)])
    unit = meta.get("unit") or DEFAULT_UNIT

    data = {
        "meta": {
            "file": meta.get("file") or "",
            "count": meta.get("count", len(records)),
            "span": meta.get("span") or _span(times),
            "meter": meta.get("meter") or "",
            "firmware": meta.get("firmware") or "",
            "labels": labels,
            "unit": unit,
            "checksum": meta.get("checksum") or _checksum_verdict(records),
            "notes": notes,
            "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
            "timezone": time.tzname[0] if time.tzname else "",
            "page_size": PAGE_SIZE,
        },
        "chart": _chart(records, times, max_points=meta.get("max_points")),
        "records": _table(records),
    }

    template = _read(os.path.join(STATIC_DIR, "report.html"))
    values = {
        "TITLE": _title(data["meta"]),
        "HEADER": _header(data["meta"]),
        "UPLOT_CSS": _read(os.path.join(VENDOR_DIR, "uPlot.min.css")),
        "REPORT_CSS": _read(os.path.join(STATIC_DIR, "report.css")),
        "UPLOT_LICENSE": _license(),
        "UPLOT_JS": _read(os.path.join(VENDOR_DIR, "uPlot.min.js")),
        "REPORT_JS": _read(os.path.join(STATIC_DIR, "report.js")),
        "DATA": _data_json(data),
    }
    return _fill(template, values)


def write_report(path, records, meta):
    """Write the report of a recording to a file."""
    html = build_report(records, meta)
    with open(path, "w") as fh:
        fh.write(html)
    return path


def _chart(records, times, max_points=None):
    """The data of the chart: the times, the four channels and the gaps.

    The chart is decimated to ``max_points`` points - with the extremes
    kept, so a spike stays visible.  A gap in the recording becomes a point
    without a value: uPlot breaks the line there.
    """
    max_points = MAX_POINTS if max_points is None else int(max_points)
    channels = [[_value(record, "ch%d" % (index + 1)) for record in records]
                for index in range(4)]
    known = [(index, time_value) for index, time_value in enumerate(times)
             if time_value is not None]
    if not known:
        return {"t": [], "ch1": [], "ch2": [], "ch3": [], "ch4": [], "raw": []}

    # The records without a time cannot be drawn - they are dropped from
    # the chart, but they stay in the table.
    index = [item[0] for item in known]
    stamp = [item[1] for item in known]
    values = [[channel[item[0]] for item in known] for channel in channels]
    gaps = find_gaps(stamp)

    if len(stamp) > max_points:
        buckets = max(1, max_points // 4)
        stamp, values, kept = decimate_series(stamp, values, buckets)
        index = [index[position] for position in kept]
        # The gaps move with the points they are between.
        gaps = [bisect.bisect_left(kept, gap) for gap in gaps]

    # The line is broken at the first point that is kept after a gap.
    breaks = {}
    for position in gaps:
        if position <= 0 or position >= len(stamp):
            continue
        breaks[position] = (stamp[position - 1] + stamp[position]) / 2.0

    chart = {"t": [], "ch1": [], "ch2": [], "ch3": [], "ch4": [], "raw": []}
    for position, record_index in enumerate(index):
        if position in breaks:
            chart["t"].append(breaks[position])
            for name in ("ch1", "ch2", "ch3", "ch4"):
                chart[name].append(None)
            chart["raw"].append("")
        chart["t"].append(stamp[position])
        for number, name in enumerate(("ch1", "ch2", "ch3", "ch4")):
            chart[name].append(values[number][position])
        chart["raw"].append(_meter_time(records[record_index]))
    return chart


def _table(records):
    """The rows of the table of the records."""
    rows = []
    for record in records:
        rows.append([
            record.get("index"),
            _meter_time(record),
            _round(record.get("ch1")),
            _round(record.get("ch2")),
            _round(record.get("ch3")),
            _round(record.get("ch4")),
            "/".join(record.get("tc_type") or []),
            "ok" if record.get("checksum_ok") else "BAD",
        ])
    return {"columns": ["index", "meter time", "ch1", "ch2", "ch3", "ch4",
                        "thermocouples", "checksum"],
            "rows": rows}


def _value(record, name):
    """The value of a channel of a record."""
    value = record.get(name)
    return value if isinstance(value, (int, float)) else None


def _round(value):
    """A channel value with the four decimals of the CSV."""
    if not isinstance(value, (int, float)):
        return None
    return round(float(value), 4)


def _span(times):
    """The time the recording covers, as a text."""
    known = [value for value in times if value is not None]
    if not known:
        return ""
    start = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(min(known)))
    end = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(max(known)))
    return "%s - %s" % (start, end)


def _checksum_verdict(records):
    """What the checksums of the records say."""
    good = sum(1 for record in records if record.get("checksum_ok"))
    return "%d of %d record(s) with a good checksum" % (good, len(records))


def _title(meta):
    """The title of the document."""
    if meta.get("file"):
        return "UT325F report - %s" % meta["file"]
    return "UT325F report"


def _header(meta):
    """The header of the report as HTML."""
    rows = [
        ("File", meta.get("file")),
        ("Meter", meta.get("meter")),
        ("Firmware", meta.get("firmware")),
        ("Records", meta.get("count")),
        ("Time span", meta.get("span")),
        ("Unit", meta.get("unit")),
        ("Channels", ", ".join(meta.get("labels") or [])),
        ("Checksum", meta.get("checksum")),
        ("Generated", meta.get("generated")),
    ]
    parts = ["<h1>UT325F report</h1>", "<dl class=\"meta\">"]
    for name, value in rows:
        if value is None or value == "":
            continue
        parts.append("<dt>%s</dt><dd>%s</dd>" % (_escape(name), _escape(value)))
    parts.append("</dl>")
    notes = meta.get("notes") or []
    if notes:
        parts.append("<ul class=\"notes\">")
        for note in notes:
            parts.append("<li>%s</li>" % _escape(note))
        parts.append("</ul>")
    parts.append(
        "<p class=\"hint\">The time axis is drawn in the time zone of the "
        "browser; the readout and the table hold the time as the meter wrote "
        "it.  A channel without a thermocouple reads 0 - the record does not "
        "carry the probe status, so the report does not claim 0 &deg;C.</p>")
    return "".join(parts)


def _escape(text):
    """A text for the HTML."""
    return (str(text)
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;"))


def _data_json(data):
    """The data of the report as JSON, safe inside a script tag."""
    text = json.dumps(data, separators=(",", ":"), allow_nan=False,
                      default=_json_default)
    # A closing tag inside the JSON would end the script element.
    return text.replace("</", "<\\/")


def _json_default(value):
    """The values JSON does not know."""
    return str(value)


def _read(path):
    """A file of the templates."""
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _license():
    """The notice of uPlot, as a comment."""
    text = _read(os.path.join(VENDOR_DIR, "uPlot.LICENSE"))
    lines = text.splitlines()
    return ("/*\n * uPlot is inlined in this report.  Its license:\n *\n"
            + "".join(" * %s\n" % line for line in lines) + " */")


def _fill(template, values):
    """Put the values into the placeholders of the template.

    The whole template is walked once, so a value that holds a placeholder
    of its own is never filled in again.
    """
    def replace(match):
        name = match.group(1)
        if name not in values:
            raise KeyError("the report template needs %r" % name)
        return values[name]

    return re.sub(r"\{\{(\w+)\}\}", replace, template)
