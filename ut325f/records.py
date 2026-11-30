"""The records the meter keeps in its internal memory.

A *Device Recording* is the meter's own memory - it is started with the
command 0x45 and stores one *Stored record* per sample.  A record is 32 bytes
and holds the four channel values, the timestamp and the thermocouple types.

The download runs **concurrently with the live stream**: the meter
interleaves the record blocks with its measurement frames, so the frames of
both kinds share one wire.
"""


from . import protocol

#: The meter never asks for more than 2500 blocks (80000 records) at once.
MAX_BLOCKS = 2500
#: How long to wait for the next block of a transfer.
BLOCK_TIMEOUT = 20.0

#: The frame types of a record transfer.
TRANSFER_TYPES = (protocol.RESP_RECORD_BLOCK, protocol.RESP_PROGRESS,
                  protocol.RESP_FINISHED)


class RecordDownload:
    """A running download of the stored records.

    The meter answers a 0x32 request with one 0x02 frame per block of 32
    records, mixed with type 0x03 (progress) and type 0x04 (finished)
    frames.  The download collects the blocks and reports the progress.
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

    @property
    def progress(self):
        """How far the download is, between 0 and 1."""
        if not self.blocks_total:
            return 0.0
        return min(1.0, self.blocks_done / float(self.blocks_total))

    def cancel(self):
        """Ask the download to stop."""
        self.cancelled = True

    async def run(self):
        """Run the download and return the records."""
        count = await self.device.record_count()
        total = protocol.blocks_for(count)
        if self.block_count:
            total = min(total, self.block_count)
        self.blocks_total = total
        if total == 0:
            self.finished = True
            return self.records

        payload = protocol.cmd_read_records_payload(self.start_block, total)
        try:
            async for frame in self.device.transfer(payload, TRANSFER_TYPES,
                                                    timeout=self.timeout):
                if frame.type == protocol.RESP_RECORD_BLOCK:
                    self.records.extend(protocol.decode_record_block(frame.body))
                    self.blocks_done += 1
                elif frame.type == protocol.RESP_PROGRESS:
                    self._progress(frame)
                elif frame.type == protocol.RESP_FINISHED:
                    break
                if self.cancelled:
                    break
        except Exception as exc:
            self.error = str(exc)
            raise
        finally:
            self.finished = True
        return self.records

    def _progress(self, frame):
        """Read the progress frame (maximum block, current block)."""
        try:
            maximum, current = protocol.decode_progress(frame.body)
        except ValueError:
            return
        if maximum:
            self.blocks_total = maximum
            self.blocks_done = max(self.blocks_done, current)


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
