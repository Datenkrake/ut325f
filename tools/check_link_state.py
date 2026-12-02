#!/usr/bin/env python3
"""Check that the browser hears about the link state at once.

The link state changes in its worker thread - a link that goes stale has to
be visible in the UI right away, not only in the log and in the next poll.

Usage:
    python3 tools/check_link_state.py
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ut325f.app.config import load as load_config
from ut325f.app.runtime import Runtime
from ut325f.link.base import LinkState


async def main():
    config = load_config(path="config.toml", env={},
                         overrides={"transport": "simulator",
                                    "data_dir": "/tmp/kilo/ut325f-linkstate"})
    runtime = Runtime(config)
    await runtime.start()
    try:
        queue = runtime.subscribe()
        # The state of the link at the moment the browser connects.
        await runtime.broadcast("state", runtime.snapshot())
        await asyncio.sleep(0.1)
        # The state event is the first thing the browser gets - drop it.
        await asyncio.wait_for(queue.get(), 5.0)

        # Now the link goes stale, the way a quiet meter does.
        runtime.link.set_state(LinkState.STALE)
        await asyncio.sleep(0.5)

        message = await asyncio.wait_for(queue.get(), 5.0)
        if "event: link" not in message:
            print("FAIL: the browser got %r instead of the link event" % message)
            return 1
        print("the browser got the link event right away:")
        print("  %s" % message.strip().replace("\n", " "))
        return 0
    finally:
        await runtime.stop()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
