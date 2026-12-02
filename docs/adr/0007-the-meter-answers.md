# 7. The meter answers: one command at a time, no degraded mode

## Status

Accepted.  Supersedes the degraded mode, the blind path and the batching of
[ADR 5](0005-target-state-and-degraded-mode.md).

## Context

ADR 5 was written for a meter whose USB link "delivers in bursts every 3 to
30 seconds, loses bytes and stalls", and whose answers "come with the next
burst".  The app grew machinery for that: commands sent in one batch with
one read back, a 30 s command timeout, a background loop that retried with
a backoff, a *degraded* flag, and a *blind path* that wrote the target
state without a read back whenever the link went quiet.

On 2026-12-02 the cause of all of it was found on the host: the serial port
was opened in canonical (line) mode with echo (commit 5bc7cad).  In raw mode
the same meter, on the same cable, delivers every frame as it is made, with
no corrupt frame, and answers 15 of 15 commands within 0.4 s
(PROTOCOL.md, "The tty was in line mode").

## Decision

- **The device sends one command at a time** and waits for its answer
  (`Device.request`), with a timeout of a few seconds (`link.command_timeout`,
  5 s).  The batching primitives (`exchange`, `request_many`) are gone;
  `write_settings` sends its writes and reads the settings back once.
- **The target state is applied once** when the link comes up, and again
  when the link comes back to *connected* while the meter is not in the
  target state - a meter that was switched off and on, or one that did not
  answer before.  There is no retry loop and no backoff.
- **There is no degraded mode and no blind path.**  A meter that does not
  answer still gets the writes; the report of the target state says that
  the read back was not answered (`answered: false`), and the settings are
  shown as unknown.

## Consequences

- A question to the meter takes a fraction of a second, so the UI can show
  the result of a write right away.
- A meter that is switched off is noticed by the stale link and by the
  unanswered read back; when it is switched on, the frames return, the link
  is connected again and the target state is applied.
- Some findings of PROTOCOL.md that were measured through the line-mode tty
  are still open ("the meter only sends on change", "the meter sleeps").
  If they hold in raw mode, this ADR is the place to revisit.
