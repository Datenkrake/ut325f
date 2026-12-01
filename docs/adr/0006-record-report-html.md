# 6. The report of a recording is one HTML file with the plot library inlined

## Status

Accepted

## Context

The *Device Recording* is the meter's own memory: it holds up to 80000
records, and the app downloads them as a CSV or a JSON file.  Those files
are data, not a document - to see what a recording holds, the user has to
open a spreadsheet or plot the file with something else.

The app itself draws a graph, but only of the **live** readings, and only of
the last hours.  A recording is a different thing: it covers the time the
meter was not connected to the app at all, and it is the only way to look at
a past measurement.

So the app needs to turn a downloaded file into a document.  Three things
make that more than a plot:

- the file has to be **readable without the app** - on a machine that does
  not run it, without a network connection and without a second file next
  to it.  It is going to be mailed around and opened months later.
- the file can be **big**: 80000 records are 80000 points, and a browser
  that draws that many points is slow.
- the data has **holes and a wrong year**: the meter was not measuring the
  whole time, and it keeps the year byte it was given - so a file that was
  downloaded while the app wrote a wrong year byte holds the wrong year in
  every record.

## Decision

**The report is a single HTML document** (`ut325f/app/report.py`).  It is
generated on demand - the endpoint `GET /api/records/{name}/report` builds
it from the file on disk - and it can also be written as a file
(`format="html"` in the download).

The document holds **everything it needs**:

- the vendored uPlot (the JavaScript, the CSS and the license) is inlined,
- the CSS and the JavaScript of the report are inlined,
- the data is a JSON block in the page.

There is no second file, no CDN and no network request.  The file opens
with a double click, years later, on a machine that knows nothing about
this project.

The **page** is a template (`ut325f/app/static/report.html`), not a Python
string: the generator fills the placeholders, so the HTML stays readable
and the CSS and the JavaScript stay in files of their own that a browser
can check.

The **chart** is decimated to `record.max_points` (5000 by default) with
the decimation the history already uses (`ut325f.history.decimate_series`):
every bucket keeps its first and its last point and the extreme of every
channel, so a spike stays visible.  The **table** keeps every record and
pages through them - the data is in the file, the browser only shows 500
rows at a time.

The **holes** in the recording become points without a value.  uPlot breaks
the line there, instead of drawing a straight line over a time the meter
was not measuring.

The **wrong year** is corrected against the time of the file, and the
report says so in its header.  The correction is only made when the
difference is more than one year - a file that holds the turn of the year
is not wrong - and the header always names the year that was corrected, so
a wrong guess stays visible instead of being hidden.

The report does **not** claim that a channel without a thermocouple reads
0 °C.  The record does not carry the probe status, so the report says that
a channel without a thermocouple reads 0 and leaves it at that.

## Consequences

- A recording can be read without the app, on any machine, forever.
- The report is generated on demand, so it always matches the file on
  disk; a file that is downloaded again gets a new report.
- A recording of 80000 records is a file of about 5 MB; the browser draws
  at most 5000 points and pages through the table.
- The header of the report carries the corrections, so the numbers in a
  report can be trusted as far as they are explained.
- The report shows the time in the time zone of the browser on the axis
  and the time of the meter in the readout and in the table - both are
  named, so neither is mistaken for the other.

## Alternatives considered

*Serve the report from the app, with the data fetched over the API.*  Rejected:
the report would only exist while the app runs, and it would need the app
for every view of it.

*A separate page of the web UI that shows a recording.*  Rejected: it does
not solve the first problem - the document has to travel on its own.

*Embed the chart as an image (a PNG of the plot).*  Rejected: the numbers
would not be readable any more, and the image cannot be zoomed.

*Draw the chart with the browser's own tools (canvas without a library).*
  Rejected: a library that draws axes, a cursor and a time scale is a lot
  of work to write again, and the app already uses uPlot.

*Keep every point of the chart.*  Rejected: 80000 points are slow to draw
  and slow to hover over, and the decimation keeps the spikes anyway.
