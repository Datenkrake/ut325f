"""Core package for the UNI-T UT325F 4-channel thermocouple meter.

The modules in here use the standard library only, so the command line tools
keep working with a plain ``python3`` - no install, no virtual environment.
The web layer lives in :mod:`ut325f.app` and may use third party packages.

Vocabulary (see ``GLOSSARY.md``):

``Meter``
    The UT325F device itself.
``Channel``
    One of the meter's four measurement inputs (CH1..CH4).
``Probe``
    The thermocouple attached to a channel.
``Sample``
    One decoded measurement frame.
``Link``
    The transport session to the meter (USB serial or Bluetooth LE).
``Link state``
    ``disconnected`` / ``connecting`` / ``connected`` / ``stale`` /
    ``reconnecting`` / ``error``.
``Device Recording``
    The meter's own internal measurement memory.
``Stored record``
    One 32-byte record downloaded from the device memory.
``App Log``
    The files this app writes (sample CSV and event log).
"""

__version__ = "0.1.0"

__all__ = ["protocol"]
