"""The report of a recording: the loader, the times and the document."""

import json
import time

import pytest

from ut325f.app import report

# --------------------------------------------------------------- the loader


def _record(index, year=2026, month=12, day=1, hour=10, minute=0, second=0,
            ch1=1.0, ch2=2.0, ch3=3.0, ch4=4.0, checksum_ok=True):
    return {
        "index": index,
        "year": year,
        "month": month,
        "day": day,
        "hour": hour,
        "minute": minute,
        "second": second,
        "ch1": ch1,
        "ch2": ch2,
        "ch3": ch3,
        "ch4": ch4,
        "tc_type": ["K", "K", "K", "K"],
        "checksum_ok": checksum_ok,
    }


def _write_csv(path, records):
    """The CSV the app writes."""
    lines = ["index,year,month,day,hour,minute,second,ch1,ch2,ch3,ch4,"
             "tc_types,checksum"]
    for record in records:
        lines.append("%d,%d,%d,%d,%d,%d,%d,%.4f,%.4f,%.4f,%.4f,%s,%s"
                     % (record["index"], record["year"], record["month"],
                        record["day"], record["hour"], record["minute"],
                        record["second"], record["ch1"], record["ch2"],
                        record["ch3"], record["ch4"],
                        "/".join(record["tc_type"]),
                        "ok" if record["checksum_ok"] else "BAD"))
    path.write_text("\n".join(lines) + "\n")
    return path


def test_the_csv_is_loaded(tmp_path):
    path = _write_csv(tmp_path / "records.csv",
                      [_record(0, ch1=21.5), _record(1, checksum_ok=False)])
    records = report.load_records(str(path))
    assert len(records) == 2
    assert records[0]["ch1"] == pytest.approx(21.5)
    assert records[0]["year"] == 2026
    assert records[0]["tc_type"] == ["K", "K", "K", "K"]
    assert records[0]["checksum_ok"] is True
    assert records[1]["checksum_ok"] is False


def test_the_json_is_loaded(tmp_path):
    path = tmp_path / "records.json"
    path.write_text(json.dumps([_record(0), _record(1)]))
    records = report.load_records(str(path))
    assert len(records) == 2
    assert records[1]["index"] == 1
    assert records[0]["tc_type"] == ["K", "K", "K", "K"]
    assert records[0]["checksum_ok"] is True


def test_both_files_give_the_same_records(tmp_path):
    csv_path = _write_csv(tmp_path / "records.csv", [_record(0), _record(1)])
    json_path = tmp_path / "records.json"
    json_path.write_text(json.dumps([_record(0), _record(1)]))
    from_csv = report.load_records(str(csv_path))
    from_json = report.load_records(str(json_path))
    assert from_csv == from_json


def test_an_empty_file_gives_no_records(tmp_path):
    path = _write_csv(tmp_path / "records.csv", [])
    assert report.load_records(str(path)) == []


# ---------------------------------------------------------------- the times


def test_the_times_are_the_local_time():
    """The meter is set to the host's local time."""
    records = [_record(0, hour=10, minute=30, second=15)]
    times, notes = report.record_times(records, time.time())
    assert notes == []
    assert times[0] == time.mktime((2026, 12, 1, 10, 30, 15, 0, 0, -1))


def test_the_year_is_corrected_against_the_reference():
    """The files of today carry the year 2074 - they show 2026."""
    records = [_record(index, year=2074) for index in range(3)]
    reference = time.mktime((2026, 12, 1, 12, 0, 0, 0, 0, -1))
    times, notes = report.record_times(records, reference)
    assert times[0] == time.mktime((2026, 12, 1, 10, 0, 0, 0, 0, -1))
    assert any("2074" in note and "2026" in note for note in notes)


def test_a_year_that_is_only_one_off_is_kept():
    """A file that holds the turn of the year is not wrong."""
    records = [_record(0, year=2025)]
    reference = time.mktime((2026, 1, 5, 12, 0, 0, 0, 0, -1))
    times, notes = report.record_times(records, reference)
    assert times[0] == time.mktime((2025, 12, 1, 10, 0, 0, 0, 0, -1))
    assert notes == []


def test_the_gaps_are_found():
    """A hole in the recording is a gap."""
    records = [_record(index, second=index) for index in range(5)]
    records.append(_record(5, second=60))
    records.append(_record(6, second=61))
    times, _notes = report.record_times(records, time.time())
    assert report.find_gaps(times) == [5]


def test_a_recording_without_a_hole_has_no_gap():
    records = [_record(index, second=index) for index in range(10)]
    times, _notes = report.record_times(records, time.time())
    assert report.find_gaps(times) == []


def test_the_sampling_interval_is_the_median():
    times = [0.0, 1.0, 2.0, 3.0, 4.0, 60.0]
    assert report.sampling_interval(times) == pytest.approx(1.0)


def test_a_backwards_step_is_a_note():
    records = [_record(0, second=10), _record(1, second=5)]
    _times, notes = report.record_times(records, time.time())
    assert any("not later" in note for note in notes)


# ---------------------------------------------------------------- the report


def _meta(**kwargs):
    meta = {"file": "ut325f-20261201-131112.csv",
            "reference": time.mktime((2026, 12, 1, 12, 0, 0, 0, 0, -1))}
    meta.update(kwargs)
    return meta


def test_the_report_holds_the_data_and_the_plot_library():
    records = [_record(index, second=index, ch1=20.0 + index) for index in range(5)]
    html = report.build_report(records, _meta())
    assert "<html" in html
    assert "uPlot" in html
    assert "ut325f-20261201-131112.csv" in html
    assert "2026-12-01 10:00:00" in html
    assert "{{" not in html


def test_the_report_holds_every_record():
    records = [_record(index, second=index) for index in range(20)]
    html = report.build_report(records, _meta())
    data = _data_of(html)
    assert len(data["records"]["rows"]) == 20
    assert data["records"]["rows"][7][0] == 7
    assert data["records"]["rows"][7][1] == "2026-12-01 10:00:07"


def test_the_report_of_an_empty_recording_is_a_page():
    html = report.build_report([], _meta())
    assert "<html" in html
    assert "the file holds no records" in html


def test_the_chart_is_decimated():
    """A long recording does not put 80000 points into the browser."""
    records = [_record(index, second=index % 60, minute=index // 60)
               for index in range(4000)]
    html = report.build_report(records, _meta(max_points=200))
    data = _data_of(html)
    assert len(data["chart"]["t"]) <= 200


def test_a_gap_becomes_a_point_without_a_value():
    """uPlot breaks the line where the value is null."""
    records = [_record(index, second=index) for index in range(5)]
    records.append(_record(5, second=60))
    records.append(_record(6, second=61))
    html = report.build_report(records, _meta())
    data = _data_of(html)
    assert None in data["chart"]["ch1"]
    assert data["chart"]["raw"][data["chart"]["ch1"].index(None)] == ""


def test_the_report_is_written_to_a_file(tmp_path):
    records = [_record(0)]
    path = tmp_path / "report.html"
    report.write_report(str(path), records, _meta())
    assert path.exists()
    assert "<html" in path.read_text()


def test_the_notes_are_in_the_header():
    records = [_record(index, year=2074) for index in range(3)]
    html = report.build_report(records, _meta())
    assert "2074" in html
    assert "corrected" in html


def _data_of(html):
    """The data of a report."""
    start = html.index('<script type="application/json" id="report-data">')
    start = html.index(">", start) + 1
    end = html.index("</script>", start)
    return json.loads(html[start:end].replace("<\\/", "</"))
