"""The meter's USB link: a CH340 serial port, read with the standard library.

The meter pushes one 56-byte frame per second on its own; nothing has to be
sent to make it talk.  The port is opened with :mod:`termios` (no pyserial)
and read in a worker thread, so the event loop is never blocked.
"""

import asyncio
import os
import termios
import threading
import time

from .base import FrameBuffer, Link, LinkError

DEFAULT_PORT = "/dev/ttyUSB0"
BAUD = 115200
#: The CH340 shows up under this name in /dev/serial/by-id.
USB_ID = "usb-1a86_USB_Serial"


def resolve_port(preferred=None, default=DEFAULT_PORT):
    """Find the meter's serial node.

    The meter re-enumerates as ttyUSB0/ttyUSB1 when it is plugged in again,
    so the stable by-id link is preferred over the numbered node.
    """
    import glob

    if preferred and preferred != default:
        return preferred
    for link in sorted(glob.glob("/dev/serial/by-id/*")):
        if USB_ID in link:
            return os.path.realpath(link)
    nodes = sorted(glob.glob("/dev/ttyUSB*"))
    return nodes[0] if nodes else default


def open_serial(port=DEFAULT_PORT, baud=BAUD):
    """Open a serial port with the standard library (no pyserial needed).

    The port is put into raw mode *completely*, the local flags included.
    A tty starts in canonical (line) mode with echo: the kernel then holds
    the binary stream back until a 0x0a byte comes by, drops bytes when the
    line buffer overflows, eats the editing characters (0x7f erases a byte,
    0x15 the whole line) and echoes every byte back to the meter.  That was
    the cause of the "bursts", the corrupt frames and the stalls of the link
    (see PROTOCOL.md, 2026-12-02).  The termios state also outlives the
    file descriptor, so every flag that matters is set here explicitly.
    """
    fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        attrs = termios.tcgetattr(fd)
        speed = getattr(termios, "B%d" % baud)
        iflag, oflag, cflag, lflag, ispeed, ospeed, cc = attrs
        iflag &= ~(termios.IGNBRK | termios.BRKINT | termios.PARMRK
                   | termios.ISTRIP | termios.INLCR | termios.IGNCR
                   | termios.ICRNL | termios.IXON | termios.IXOFF
                   | termios.IXANY | termios.INPCK | termios.IGNPAR)
        oflag &= ~termios.OPOST
        cflag &= ~(termios.CSIZE | termios.PARENB | termios.CSTOPB
                   | termios.CRTSCTS)
        cflag |= termios.CS8 | termios.CREAD | termios.CLOCAL
        lflag &= ~(termios.ICANON | termios.ECHO | termios.ECHOE
                   | termios.ECHOK | termios.ECHONL | termios.ECHOCTL
                   | termios.ECHOKE | termios.ISIG | termios.IEXTEN)
        cc = list(cc)
        cc[termios.VMIN] = 0
        cc[termios.VTIME] = 0
        termios.tcsetattr(fd, termios.TCSANOW,
                          [iflag, oflag, cflag, lflag, speed, speed, cc])
        termios.tcflush(fd, termios.TCIFLUSH)
    except Exception:
        os.close(fd)
        raise
    return fd


def read_frames(fd, stop_at=None):
    """Yield the complete frames of a serial port, one by one.

    This is the blocking version, for the command line tools.  The USB link
    occasionally drops or repeats a byte, which corrupts one frame and leaves
    the stream misaligned.  A frame is only accepted when its checksum
    matches; otherwise the reader resynchronises on the next sync marker.
    """
    buffer = FrameBuffer()
    while stop_at is None or time.time() < stop_at:
        try:
            chunk = os.read(fd, 4096)
        except BlockingIOError:
            time.sleep(0.02)
            continue
        except OSError:
            return
        if not chunk:
            time.sleep(0.02)
            continue
        yield from buffer.feed(chunk)


class SerialLink(Link):
    """The USB transport."""

    transport = "usb"
    # A quiet port is not a broken port: the meter may be in a state where
    # it does not push frames (the clock badge, for example).  Reopening
    # the port does not help there and it puts the USB link under strain.
    reopen_on_stale = False

    def __init__(self, port=DEFAULT_PORT, baud=BAUD, on_frame=None, on_state=None):
        super().__init__(on_frame=on_frame, on_state=on_state)
        self.port = port
        self.baud = baud
        #: The node that was opened - the meter re-enumerates when it is
        #: plugged in again, so it is not the same every time.
        self.path = None
        self._fd = None
        self._thread = None
        self._stop = threading.Event()
        self._buffer = FrameBuffer()

    async def _open(self):
        self._stop.clear()
        # The node is looked up every time the port is opened: the meter
        # re-enumerates as ttyUSB0/ttyUSB1 when the cable is plugged in
        # again, and a node that was resolved once is a dead end after
        # that.
        self.path = resolve_port(self.port)
        try:
            self._fd = await asyncio.to_thread(open_serial, self.path, self.baud)
        except PermissionError as exc:
            raise LinkError(
                "cannot open %s: %s - add your user to the 'dialout' group"
                % (self.path, exc)) from exc
        except OSError as exc:
            raise LinkError("cannot open %s: %s" % (self.path, exc)) from exc
        self._thread = threading.Thread(target=self._read_loop, name="ut325f-serial",
                                        daemon=True)
        self._thread.start()

    async def _close(self):
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            await asyncio.to_thread(thread.join, 2.0)
        fd, self._fd = self._fd, None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    async def _write(self, frame):
        if self._fd is None:
            raise LinkError("the serial port is not open")
        await asyncio.to_thread(self._write_blocking, frame)

    def _write_blocking(self, frame):
        written = 0
        while written < len(frame):
            written += os.write(self._fd, frame[written:])

    def _read_loop(self):
        """Read the port until the link is closed.

        The meter sends its frames in packets, so one read often holds
        several of them.  They are pushed as a burst, so the app can give
        them the times the meter made them.
        """
        buffer = self._buffer
        while not self._stop.is_set():
            try:
                chunk = os.read(self._fd, 4096)
            except BlockingIOError:
                time.sleep(0.02)
                continue
            except OSError:
                if not self._stop.is_set():
                    self.set_state(self.state, "the serial port disappeared")
                return
            if not chunk:
                time.sleep(0.02)
                continue
            frames = list(buffer.feed(chunk))
            if frames:
                self.push_frames(frames)
