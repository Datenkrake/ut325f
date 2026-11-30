"""The console script: ``ut325f``.

One foreground process owns the device link, the MQTT publisher and the HTTP
server.  A clean shutdown publishes the MQTT ``offline`` status, so the
consumers know that the readings have stopped.
"""

import argparse
import asyncio
import logging
import signal
import sys

from .config import load as load_config
from .logging_setup import setup_logging
from .server import create_app

LOG = logging.getLogger("ut325f")


def parse_args(argv=None):
    """The command line of the app."""
    parser = argparse.ArgumentParser(
        prog="ut325f",
        description="Control and monitor a UNI-T UT325F thermocouple meter.")
    parser.add_argument("--config", default="config.toml",
                        help="the configuration file (default: config.toml)")
    parser.add_argument("--host", default=None,
                        help="the address to listen on (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=None,
                        help="the port to listen on (default: 8765)")
    parser.add_argument("--transport", choices=("usb", "ble", "simulator"),
                        default=None, help="the transport to open on start")
    parser.add_argument("--simulate", action="store_true",
                        help="run against the synthetic meter")
    parser.add_argument("--serial-port", default=None,
                        help="the meter's serial port")
    parser.add_argument("--ble-address", default=None,
                        help="the meter's Bluetooth address")
    parser.add_argument("--data-dir", default=None,
                        help="the directory the app writes to")
    parser.add_argument("--mqtt", dest="mqtt", action="store_true", default=None,
                        help="publish to MQTT")
    parser.add_argument("--no-mqtt", dest="mqtt", action="store_false",
                        help="do not publish to MQTT")
    parser.add_argument("--mqtt-host", default=None, help="the MQTT broker")
    parser.add_argument("--mqtt-port", type=int, default=None,
                        help="the port of the MQTT broker")
    parser.add_argument("--mqtt-prefix", default=None, help="the MQTT topic prefix")
    parser.add_argument("--log-level", default="INFO",
                        help="the log level (default: INFO)")
    return parser.parse_args(argv)


def build_config(args):
    """The configuration, with the command line applied."""
    overrides = {
        "host": args.host,
        "port": args.port,
        "transport": "simulator" if args.simulate else args.transport,
        "serial_port": args.serial_port,
        "ble_address": args.ble_address,
        "data_dir": args.data_dir,
        "mqtt": args.mqtt,
        "mqtt_host": args.mqtt_host,
        "mqtt_port": args.mqtt_port,
        "mqtt_prefix": args.mqtt_prefix,
    }
    return load_config(path=args.config, overrides=overrides)


async def serve(config):
    """Run the HTTP server until the process is asked to stop."""
    import uvicorn

    app = create_app(config)
    server = uvicorn.Server(uvicorn.Config(app, host=config.get("server", "host"),
                                           port=config.get("server", "port"),
                                           log_level="info", access_log=False))

    stop = asyncio.Event()

    def request_stop():
        LOG.info("stopping")
        stop.set()
        server.should_exit = True

    loop = asyncio.get_running_loop()
    for signame in ("SIGINT", "SIGTERM"):
        try:
            loop.add_signal_handler(getattr(signal, signame), request_stop)
        except (NotImplementedError, AttributeError):
            pass

    await server.serve()
    return 0


def main(argv=None):
    """The entry point of the console script."""
    args = parse_args(argv)
    config = build_config(args)
    setup_logging(config.data_dir, getattr(logging, args.log_level.upper(),
                                           logging.INFO))
    LOG.info("the app listens on http://%s:%s",
             config.get("server", "host"), config.get("server", "port"))
    try:
        return asyncio.run(serve(config))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
