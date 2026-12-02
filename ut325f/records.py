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
#: How many blocks one command asks for.  One at a time was chosen when the
#: USB link seemed to lose bytes in long transfers - that was the line-mode
#: tty (PROTOCOL.md, 2026-12-02).  It stays until a download of many blocks
#: per command has been measured in raw mode.
BLOCKS_PER_COMMAND = 1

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
                 timeout=None, blocks_per_command=None, retries=None,
                 retry_pause=None):
        self.device = device
        self.start_block = start_block
        self.block_count = block_count
        self.timeout = BLOCK_TIMEOUT if timeout is None else timeout
        #: How many blocks one command asks for.
        self.blocks_per_command = (BLOCKS_PER_COMMAND
                                   if blocks_per_command is None
                                   else max(1, blocks_per_command))
        #: How often a command is sent again while the meter sleeps.
        self.retries = RETRIES if retries is None else retries
        #: The pause between two attempts.
        self.retry_pause = RETRY_PAUSE if retry_pause is None else retry_pause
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
        #: The number of records the meter reported, if it answered.
        self._count = None

    @property
    def progress(self):
        """How far the download is, between 0 and 1."""
        if not self.blocks_total:
            return 0.0
        return min(1.0, self.blocks_done / float(self.blocks_total))

    @property
    def count(self):
        """The number of records the meter reported, once it answered."""
        return self._count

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
        self._count = count
        total = protocol.blocks_for(count)
        if self.block_count:
            total = min(total, self.block_count)
        self.blocks_total = total
        if total == 0:
            self.finished = True
            return self.records

        #: The blocks we asked for - the meter may report more.
        self._wanted = total
        # The blocks are asked for in runs of blocks_per_command (see
        # BLOCKS_PER_COMMAND); a run that is not answered is asked again.
        for start, span in _chunks(range(self.start_block,
                                        self.start_block + total),
                                   self.blocks_per_command):
            if self.cancelled:
                break
            await self._ask_for(start, span)

        self.finished = True

        # A block that did not arrive (or did not survive its checksum)
        # is asked for again - every block carries its index.
        if not self.cancelled:
            await self._fill_the_gaps()

        self.records = self._assemble()
        self.blocks_done = len(self._blocks)
        if not self.records:
            self.error = self._failure()
        return self.records

    def _failure(self):
        """Why the download did not bring the records."""
        missing = self._missing()
        if not missing:
            return "the meter did not answer the download command 0x32"
        return ("the meter did not answer the download command 0x32 for "
                "%d block(s): %s"
                % (len(missing),
                   ", ".join(str(index) for index in missing[:10])))

    async def _ask_for(self, start, span):
        """Ask for a run of blocks until they arrive.

        The meter sleeps, so the command is sent again and again until the
        blocks come or the attempts run out.
        """
        payload = protocol.cmd_read_records_payload(start, span)
        for _attempt in range(self.retries):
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
                return
            except Exception as exc:
                self.error = str(exc)
                if self.cancelled or self._blocks:
                    return
                # Nothing came at all - the meter is asleep.  Ask again.
                await asyncio.sleep(self.retry_pause)

    async def _record_count(self):
        """The number of stored records.

        The question is asked again when it is not answered - cheap, and a
        meter that is just being switched on gets the time it needs.
        """
        for _attempt in range(self.retries):
            try:
                return await self.device.record_count(timeout=self.timeout)
            except Exception as exc:
                self.error = str(exc)
                await asyncio.sleep(self.retry_pause)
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
        # The meter fills the last block up to its full size, even when the
        # record count does not fill it.  The records past the count are
        # padding without a valid checksum - they are dropped, so the
        # download holds exactly the records the meter reported.
        if self._count is not None:
            records = [record for record in records
                       if record["index"] < self._count]
        # The block counts as arrived even when it held nothing but
        # padding - otherwise it would be asked for again and again.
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
            # Ask for the missing blocks in small chunks, so one lost block
            # does not cost a whole transfer.
            for start, count in _chunks(missing, self.blocks_per_command):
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


def _chunks(indices, size):
    """The indices as ``(start, count)`` runs of consecutive blocks.

    A run is at most ``size`` blocks long and never spans a gap: the
    missing blocks of a download are not consecutive, and ``(3, 2)`` for
    the blocks 3 and 7 would ask for the blocks 3 and 4.
    """
    chunks = []
    for index in sorted(indices):
        if chunks:
            start, count = chunks[-1]
            if index == start + count and count < size:
                chunks[-1] = (start, count + 1)
                continue
        chunks.append((index, 1))
    return chunks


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
