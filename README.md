# uni-t_utils

Tools for the UNI-T UT325F 4-channel thermocouple meter (and its siblings in
the UT3xx line), reverse engineered from the vendor's own Windows app and
verified against the hardware.

The repository holds two things:

- the **command line tools**, which use the standard library only - no
  pyserial, no bleak, no install;
- the **web app**, which controls the meter, shows the readings in a
  browser and publishes them to MQTT.

## The web app

<img width="1859" height="1072" alt="image" src="https://github.com/user-attachments/assets/7ea2ff5f-0db7-488b-9dbc-b84e984bf030" />


```bash
uv sync                     # the virtual environment with fastapi and paho-mqtt
uv run ut325f               # the app on http://127.0.0.1:8765
```

The app talks to the meter over USB, over Bluetooth LE or against a
synthetic meter:

```bash
uv run ut325f --simulate        # the synthetic meter, no hardware needed
uv run ut325f --port 8765       # another port
uv run ut325f --transport ble   # start over Bluetooth
uv run ut325f --mqtt --mqtt-host broker.local
```

The configuration lives in `config.toml`; every value can be overridden by
an environment variable (`UT325F_*`) or by a command line flag - see
`ut325f --help`.  The app writes its log and the downloaded records below
`data/`.

The meter is found by its name over Bluetooth (`UT325F <serial>`), so no
address of a particular unit is needed - every meter has its own.

The browser shows the four channels, a graph of the last hours, the
settings of the meter, the stored records, the MQTT state and the event
log.  The API is documented at `/api/docs`.

### The state of the meter

When the link comes up, the app puts the meter into the state the readings
make sense in: the sampling interval of one second, degrees Celsius, HOLD
off and the device recording running.  Only the settings with a confirmed id
are written - the app never resets the meter by itself; the factory reset
stays a button.

The meter does not always answer.  When it does not, the app keeps the
readings coming in, marks the settings as *unknown* (instead of showing a
stale value) and retries in the background until the meter talks again.  The
UI shows a `degraded` flag next to the link state.

## The command line tools

The scripts are thin wrappers around the `ut325f` package and work with a
plain `python3`:

```bash
python3 unit325f.py                 # stream over USB serial (/dev/ttyUSB0)
python3 unit325f.py --csv           # CSV on stdout
python3 unit325f_ble.py             # stream over Bluetooth LE
python3 unit325f.py --seconds 30    # stop after 30 s (default: until ctrl-c)
```

```
T1   23.158 T2    0.000 T3    0.000 T4    0.000 | aux   23.844 | 00 30 30 30
```

`C` marks the channel status bytes (`00` = thermocouple attached, `30` = none).

### Stored records

The meter keeps recordings in its internal memory. Downloading them uses the
same serial link:

```bash
python3 unit325f_records.py -o records.csv      # download everything
python3 unit325f_records.py --json -o records.json
python3 unit325f_records.py --blocks 10          # only the first 10 blocks
python3 unit325f_records.py -p /dev/ttyUSB1      # another port
```

Only read-only commands are sent (`0x30` device info, `0x33` record count,
`0x32` read records). The CSV has one row per record with the timestamp, the
four channel temperatures, the thermocouple types and the checksum verdict.

### The report of a recording

Every downloaded recording can be turned into a **report**: one HTML file
with the plot of the four channels and the table of the records.  It holds
the plot library and the data, so it opens with a double click - without
the app, without a network connection and without a second file next to it.

In the web UI, the *Records* tab writes the report next to the other files
(the download format `HTML`), and every downloaded file gets a link to its
report:

```
http://127.0.0.1:8765/api/records/ut325f-20261201-131112.csv/report
http://127.0.0.1:8765/api/records/ut325f-20261201-131112.csv/report?download=1
```

The report corrects a wrong year against the time of the file and says so
in its header, and it breaks the line where the meter was not measuring
instead of drawing over the hole.  `docs/adr/0006-record-report-html.md`
tells why it is built the way it is.

### Controlling the meter

```bash
python3 unit325f_ctl.py info         # name and firmware
python3 unit325f_ctl.py settings     # HOLD, Bluetooth, interval, unit, ...
python3 unit325f_ctl.py count        # stored record count
python3 unit325f_ctl.py interval 1   # set the sampling interval to 1 s
python3 unit325f_ctl.py start        # start recording
python3 unit325f_ctl.py stop         # stop recording
python3 unit325f_ctl.py ble on       # turn the meter's Bluetooth on or off
```

If the meter gets stuck showing a clock badge and a difference mode instead of
live readings, `unit325f_recover.py` resets its settings (the stored records
are kept), sets the interval back to one second and starts the recording.

```bash
python3 unit325f_recover.py
```

## The package

```
ut325f/
  protocol.py     the bytes on the wire: framing, checksums, the decoders
  settings.py     the settings of the meter: the 0x35 answer and the 0x43 write
  device.py       the meter as an object with named operations
  records.py      the stored records: the count, the download, the erase
  recovery.py     the reset to the known state
  target.py       the target state the app writes when the link comes up
  history.py      the ring buffer of the samples of the last 24 hours
  events.py       the event bus
  link/           the transports: serial, ble, simulator
  app/            the web layer: config, server, mqtt, logging, report, static files
```

`ut325f.protocol` and everything below it uses the standard library only.
`ut325f.app` uses fastapi, uvicorn and paho-mqtt.

## The protocol

`PROTOCOL.md` documents the transport, the frame layout in both directions,
the command set, the setting ids and the record layout, with the evidence
behind each claim.

`GLOSSARY.md` names the things this project talks about - in particular the
difference between the *Device Recording* (the meter's own memory) and the
*App Log* (the files the app writes), and between the *link state* and the
MQTT `online`/`offline`.

`docs/adr/` holds the decisions that shaped the app.

## Tests

```bash
uv run pytest                        # the whole suite
python3 tests/test_capture.py        # decode the real capture in tests/
python3 tests/test_tools.py          # both tools against a simulated meter
python3 tools/check_ui.py            # the web UI in a real browser
python3 tools/check_report.py REPORT.html   # a report in a real browser
python3 tools/test_broker.py         # a tiny MQTT broker for the tests
```

`tools/` also holds the spikes that were used against the hardware - the
scripts that measured the USB link, the delay of the answers and the layout
of the settings.  `PROTOCOL.md` names them and what they showed.

The vendor's Windows app (`UT325F release.exe`) is in `UT325F/`; it was used
as the reference for the protocol.  The file is not in git - it is 16 MB of
vendor binaries, and it is not ours to redistribute.

## License

MIT - see [LICENSE](LICENSE).
