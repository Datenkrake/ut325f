# 2. One foreground process, one dispatcher

## Status

Accepted

## Context

The meter pushes a frame per second and answers the commands on the same
wire.  The app has to do several things with those frames at the same time:
keep them in the history, write them to the app log, publish them to MQTT
and push them to the browsers.

There is also a second source of events: the *link state* changes when the
meter is switched off or the cable is pulled.

If every consumer read the frames on its own, the order of the MQTT
messages, the log file and the browser would differ - and a consumer that
was slow would hold the wire.

## Decision

One foreground process owns everything: the device link, the MQTT publisher
and the HTTP server.

The blocking parts of the transports (reading the serial port, the D-Bus
main loop) run in worker threads.  They hand their frames to an asyncio
queue with `loop.call_soon_threadsafe`, so nothing else in the app has to
know about threads.

A single **dispatcher** takes the samples out of that queue and hands them
to the history, the app log, the MQTT publisher and the SSE broadcasters -
in that order.  There is exactly one place where a sample is fanned out, so
the MQTT messages, the log file and the browser always agree.

The device layer matches an answer to its command by the **response type**,
never by the order in which the frames arrive: the meter interleaves its
live frames with the answers.

## Consequences

- The MQTT messages, the log and the browser show the same samples in the
  same order.
- A slow browser cannot hold up the MQTT publishing: the SSE queues are
  bounded and the oldest messages are dropped.
- A broker that is not reachable never reaches the device path: the
  publisher catches its own errors.
- The app is a single process; there is no queue between the reading and
  the publishing.

## Alternatives considered

*One process per job (a reader, a publisher, a web server).*  Rejected: the
frames would have to be handed between the processes, and the ordering
would be lost.

*Let every consumer read the frames itself.*  Rejected: the ordering would
depend on the scheduling, and the transport would be read by several
threads at once.
