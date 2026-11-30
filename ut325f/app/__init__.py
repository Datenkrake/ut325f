"""The web layer of the UT325F app.

Everything in here may use third party packages (fastapi, uvicorn and
paho-mqtt).  The core package :mod:`ut325f` never imports this package, so
the command line tools keep working with a plain ``python3``.
"""

__all__ = ["config", "logging_setup", "mqtt", "server"]
