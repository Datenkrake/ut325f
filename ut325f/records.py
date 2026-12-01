"""The records the meter keeps in its internal memory.

A *Device Recording* is the meter's own memory - it is started with the
command 0x45 and stores one *Stored record* per sample.  A record is 32 bytes
and holds the four channel values, the timestamp and the thermocouple types.

The download runs **concurrently with the live stream**: the meter
interleaves the record blocks with its measurement frames, so the frames of
both kinds share one wire.
"""


import asyncio

from . import protocol
from .device import DeviceError

#: The meter never asks for more than 2500 blocks (80000 records) at once.
MAX_BLOCKS = 2500
#: How long to wait for the next block of a transfer.
BLOCK_TIMEOUT = 20.0
#: How often the download command is sent again while the meter sleeps.
RETRIES = 6
#: The pause between two attempts.
RETRY_PAUSE = 3.0

#: The frame types of a record transfer.
TRANSFER_TYPES = (protocol.RESP_RECORD_BLOCK, protocol.RESP_PROGRESS,
                  protocol.RESP_FINISHED)


class RecordDownload:
    """A running download of the stored records.

    The meter answers a 0x32 request with one 0x02 frame per block of 32
    records, mixed with type 0x03 (progress) and type 0x04 (finished)
    frames.  The download collects the blocks and reports the progress.

    Every block carries the index it starts at, so a block that the USB
    link lost on the way is noticed and asked for again.
    """

    def __init__(self, device, start_block=0, block_count=None,
                 timeout=BLOCK_TIMEOUT):
        self.device = device
        self.start_block = start_block
        self.block_count = block_count
        self.timeout = timeout
        self.records = []
        self.blocks_done = 0
        self.blocks_total = block_count or 0
        self.cancelled = False
        self.finished = False
        self.error = None
        #: The blocks that arrived, by their index.
        self._blocks = {}
        #: The number of blocks the download asked for.
        self._wanted = 0

    @property
    def progress(self):
        """How far the download is, between 0 and 1."""
        if not self.blocks_total:
            return 0.0
        return min(1.0, self.blocks_done / float(self.blocks_total))

    @property
    def missing(self):
        """The blocks that never arrived."""
        return self._missing()

    def cancel(self):
        """Ask the download to stop."""
        self.cancelled = True

    async def run(self):
        """Run the download and return the records."""
        count = await self._record_count()
        if count is None:
            raise DeviceError("the meter did not report its record count")
        total = protocol.blocks_for(count)
        if self.block_count:
            total = min(total, self.block_count)
        self.blocks_total = total
        if total == 0:
            self.finished = True
            return self.records

        payload = protocol.cmd_read_records_payload(self.start_block, total)
        #: The blocks we asked for - the meter may report more.
        self._wanted = total
        # The meter sleeps: it answers a command only when it is awake, and
        # it wakes up when something happens.  So the command is sent again
        # and again until the blocks arrive.
        for _attempt in range(RETRIES):
            try:
                async for frame in self.device.transfer(
                        payload, TRANSFER_TYPES, timeout=self.timeout):
                    if frame.type == protocol.RESP_RECORD_BLOCK:
                        self._add_block(frame)
                    elif frame.type == protocol.RESP_PROGRESS:
                        self._progress(frame)
                    elif frame.type == protocol.RESP_FINISHED:
                        break
                    if self.cancelled:
                        break
                break
            except Exception as exc:
                self.error = str(exc)
                if self.cancelled or self._blocks:
                    break
                # Nothing came at all - the meter is asleep.  Ask again.
                await asyncio.sleep(RETRY_PAUSE)
        self.finished = True

        # The USB link loses bytes in the bursts: a block that did not
        # survive the checksum is missing.  They are asked for again.
        if not self.cancelled:
            await self._fill_the_gaps()

        self.records = self._assemble()
        self.blocks_done = len(self._blocks)
        return self.records

    async def _record_count(self):
        """The number of stored records.

        The answer of a command can be lost: the USB link drops bytes in
        the bursts, and a frame that follows a lost byte does not survive
        the checksum.  So the question is asked again until it is answered.
        """
        for _attempt in range(RETRIES):
            try:
                return await self.device.record_count(timeout=self.timeout)
            except Exception as exc:
                self.error = str(exc)
                await asyncio.sleep(RETRY_PAUSE)
        return None

    def _add_block(self, frame):
        """Take one block of records."""
        try:
            records = protocol.decode_record_block(frame.body)
        except ValueError:
            return
        if not records:
            return
        index = records[0]["block"]
        self._blocks[index] = records
        self.blocks_done = max(self.blocks_done, len(self._blocks))

    def _missing(self):
        """The blocks that did not arrive."""
        wanted = range(self.start_block, self.start_block + self._wanted)
        return [index for index in wanted if index not in self._blocks]

    async def _fill_the_gaps(self):
        """Ask for the blocks that were lost on the way."""
        for _attempt in range(3):
            missing = self._missing()
            if not missing:
                return
            # Ask for the missing blocks in runs, so one lost block does
            # not cost a whole transfer.
            for start, count in _runs(missing):
                if self.cancelled:
                    return
                payload = protocol.cmd_read_records_payload(start, count)
                try:
                    async for frame in self.device.transfer(
                            payload, TRANSFER_TYPES, timeout=self.timeout):
                        if frame.type == protocol.RESP_RECORD_BLOCK:
                            self._add_block(frame)
                        elif frame.type == protocol.RESP_FINISHED:
                            break
                except Exception as exc:
                    self.error = str(exc)
                    return

    def _assemble(self):
        """The records of the blocks that arrived, in order."""
        records = []
        for index in sorted(self._blocks):
            records.extend(self._blocks[index])
        return records

    def _progress(self, frame):
        """Read the progress frame (maximum block, current block)."""
        try:
            maximum, current = protocol.decode_progress(frame.body)
        except ValueError:
            return
        if maximum:
            self.blocks_total = maximum
            self.blocks_done = max(self.blocks_done, current)


def _runs(indices):
    """The indices as runs of consecutive blocks."""
    runs = []
    start = None
    previous = None
    for index in indices:
        if start is None:
            start = previous = index
            continue
        if index == previous + 1:
            previous = index
            continue
        runs.append((start, previous - start + 1))
        start = previous = index
    if start is not None:
        runs.append((start, previous - start + 1))
    return runs


def write_csv(path, records):
    """Write the records as CSV."""
    import csv

    with open(path, "w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(protocol.CSV_HEADER)
        for record in records:
            writer.writerow(protocol.record_to_row(record))


def write_json(path, records):
    """Write the records as JSON."""
    import json

    out = []
    for record in records:
        item = dict(record)
        item.pop("raw", None)
        out.append(item)
    with open(path, "w") as fh:
        json.dump(out, fh, indent=1)
