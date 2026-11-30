"""Shared fixtures of the test suite."""

import asyncio
import os
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)


@pytest.fixture
def anyio_backend():
    return "asyncio"


def run(coro):
    """Run a coroutine in a fresh event loop."""
    return asyncio.run(coro)
