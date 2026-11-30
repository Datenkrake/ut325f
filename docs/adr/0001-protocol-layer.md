# 1. The protocol layer stays a pure module

## Status

Accepted

## Context

The protocol of the UT325F was reverse engineered from the vendor's own
Windows app and verified against the hardware.  The first version of the
tools was a set of flat scripts in one directory, each of them with its own
copy of the frame decoder.

That worked, but it had three problems: the decoder was duplicated, the
settings layout was only documented in a comment, and the "what does this
byte mean" knowledge was spread over five files.

## Decision

The wire protocol lives in exactly one module, `ut325f/protocol.py`.  It is
a pure module: it takes bytes and gives bytes back, it knows nothing about
the transport, about asyncio or about the web layer.

Around it sit three layers, each of which only knows the one below it:

```
ut325f/protocol.py   the bytes on the wire
ut325f/link/         the transport (USB, BLE, simulator)
ut325f/device.py     the meter as an object with named operations
ut325f/app/          the web layer
```

The `link` layer moves frames and nothing else.  The `device` layer turns
the frames into named operations (`set_interval`, `record_count`, …).  The
`app` layer owns the process.

The flat scripts stay in the repository as thin wrappers, so `python3
unit325f.py` keeps working with a plain interpreter.

## Consequences

- The protocol can be tested without a meter: `tests/test_protocol.py` and
  the real capture in `tests/capture_records.bin`.
- The transport can be swapped without touching the protocol.
- The core package uses the standard library only, so the command line
  tools need no virtual environment.
- The settings layout is documented in one place (`ut325f/settings.py`) and
  the parts that are not confirmed are marked as such.

## Alternatives considered

*Keep the flat scripts as they were.*  Rejected: the decoder was already
duplicated once (in `unit325f_ble.py`), and the app needs the same code.

*Put the protocol into the web layer.*  Rejected: the command line tools
would then need fastapi, and the protocol would be hard to test on its own.
