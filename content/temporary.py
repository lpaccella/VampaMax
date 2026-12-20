"""Stage one bounded transfer in a private, automatically removed file."""

import asyncio
from contextlib import aclosing
from dataclasses import dataclass
import fcntl
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryFile
from uuid import UUID


ORDINARY_BYTES = 100_000_000
ABSOLUTE_BYTES = 200_000_000


async def wait_for_processor_cleanup(attempt_id, sockets):
    """Wait for the receiver to remove its lease after closing the attempt."""
    while processor_has_artifacts(attempt_id, sockets):
        await asyncio.sleep(0.05)


def processor_has_artifacts(attempt_id, sockets):
    name = f"{UUID(int=attempt_id).hex}.active"
    return any(_processor_busy(Path(socket).with_name(name)) for socket in sockets)


def _processor_busy(lease):
    try:
        with lease.open("rb") as file:
            fcntl.flock(file, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except FileNotFoundError:
        return False
    except BlockingIOError:
        return True
    return False


class SizeLimit(Exception):
    def __init__(self, observed):
        self.cause = "absolute_limit" if observed > ABSOLUTE_BYTES else "size_decision_required"
        super().__init__(self.cause)


@dataclass
class TransferRecord:
    limit: int
    indexed_bytes: int | None = None
    announced_bytes: int | None = None
    received_bytes: int = 0
    written_bytes: int = 0
    sha256: str | None = None
    cause: str = "interrupted"

    def check_size(self, size):
        if size is not None and size > self.limit:
            raise SizeLimit(size)


class CompletedResponse:
    """Replay the verified file through the existing consumer interface."""

    def __init__(self, response, file, digest):
        self.status_code = response.status_code
        self.headers = response.headers
        self.peer_ip = response.peer_ip
        self.file = file
        self.sha256 = digest

    async def aiter_bytes(self):
        while chunk := self.file.read(64 * 1024):
            yield chunk


async def consume_bounded(response, consume, record):
    length = response.headers.get("content-length")
    if length is not None:
        record.announced_bytes = int(length)
        record.check_size(record.announced_bytes)

    digest = sha256()
    with TemporaryFile("w+b") as file:
        async with aclosing(response.aiter_bytes()) as chunks:
            async for chunk in chunks:
                record.received_bytes += len(chunk)
                allowed = min(len(chunk), record.limit - record.written_bytes)
                if allowed:
                    part = memoryview(chunk)[:allowed]
                    record.written_bytes += file.write(part)
                    digest.update(part)
                record.check_size(record.received_bytes)
        file.seek(0)
        record.sha256 = digest.hexdigest()
        record.cause = "consumer_failed"
        await consume(CompletedResponse(response, file, record.sha256))
        record.cause = "complete"
