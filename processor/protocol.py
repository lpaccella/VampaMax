"""Private transfer: metadata by default, transient selected text only on opt-in.

No text is logged or written beyond the attempt tmpfs. The child pipe and the
private socket are the only text channels; the worker redacts before analysis.
"""

from collections.abc import Mapping
from contextlib import contextmanager, suppress
import ctypes
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import select
import signal
import socket
import struct
import subprocess
import sys
import tempfile
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import UUID


ENDPOINT = Path("/run/handoff/receive.sock")
HEADER = struct.Struct("!16sQ")
RESULT = struct.Struct("!16sBQ32s")
FRAME = struct.Struct("!I")
MAX_BYTES = 200_000_000
MAX_FRAME_BYTES = 1 << 20
MAX_PAGE_DETAILS = 8192
PROCESS_SECONDS = 120
PR_SET_CHILD_SUBREAPER = 36


class _PeerClosed(Exception):
    pass


class _OperationFailed(Exception):
    pass


def _io_timeout(_signal, _frame):
    raise TimeoutError


@contextmanager
def _io_deadline(deadline):
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError
    signal.setitimer(signal.ITIMER_REAL, remaining)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)


def _adopt_tool_processes():
    # Linux PR_SET_CHILD_SUBREAPER makes orphaned OCR tools waitable here.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "Cannot supervise processor children")


def _stop_operation(operation):
    with suppress(ProcessLookupError):
        os.killpg(operation.pid, signal.SIGKILL)
    operation.wait()
    # The operation owns a process group. Its tools stay in that group even
    # when the group leader dies. Reap them before removing the work directory.
    while True:
        try:
            os.waitpid(-operation.pid, 0)
        except ChildProcessError:
            return


def _run_operation(peer, path, operation, *, deadline, arguments=None):
    if peer.poll(0):
        raise _PeerClosed
    payload = json.dumps(arguments).encode("ascii")
    with subprocess.Popen(
        [sys.executable, "-I", str(Path(__file__).resolve()), operation, str(path), str(deadline)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        start_new_session=True,
    ) as child:
        try:
            while True:
                # The worker half-closes its write end after supplying the
                # scope. POLLHUP detects a full disconnect during extraction.
                if peer.poll(0):
                    raise _PeerClosed
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError
                try:
                    output, _ = child.communicate(input=payload, timeout=min(remaining, 0.1))
                except subprocess.TimeoutExpired:
                    payload = None
                    continue
                break
        except BaseException:
            _stop_operation(child)
            raise
    if child.returncode or not 0 < len(output) <= MAX_FRAME_BYTES:
        raise _OperationFailed
    result = json.loads(output)
    error = result.get("error")
    if error is not None:
        raise OSError(error, "Processor resource limit")
    return result


def _child_operation(operation, path, deadline):
    from processor.documents import inspect_document

    tempfile.tempdir = str(path.parent)
    arguments = json.load(sys.stdin)
    try:
        if operation == "inspect":
            info = inspect_document(path)
            result = {"format": info.format, "page_count": info.page_count, "cause": info.cause}
        else:
            result = _coverage(path, arguments["page_count"], arguments["format"], arguments["scope"], deadline)
    except MemoryError:
        result = {"error": errno.ENOMEM}
    except OSError as error:
        if error.errno not in (errno.ENOSPC, errno.ENOMEM, errno.EFBIG):
            raise
        result = {"error": error.errno}
    json.dump(result, sys.stdout, separators=(",", ":"), ensure_ascii=True)


@contextmanager
def _attempt_lease(identity, peer):
    lease = ENDPOINT.with_name(f"{identity}.active")
    with lease.open("xb") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        try:
            if peer.poll(0):
                raise _PeerClosed
            yield
        finally:
            lease.unlink()


def _send_frame(stream, data):
    payload = json.dumps(data, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    stream.write(FRAME.pack(len(payload)) + payload)
    stream.flush()


def _receive_scope(stream, count):
    length = stream.read(FRAME.size)
    if len(length) != FRAME.size:
        return None
    size, = FRAME.unpack(length)
    if not 0 < size <= MAX_FRAME_BYTES:
        return None
    payload = stream.read(size)
    if len(payload) != size or stream.read(1):
        return None
    try:
        scope = json.loads(payload)
    except (ValueError, RecursionError):
        return None
    if not isinstance(scope, Mapping) or type(scope.get("ocr_if_needed")) is not bool:
        return None
    if type(scope.get("evidence", False)) is not bool:
        return None
    ranges = scope.get("ranges")
    if not isinstance(ranges, list):
        return None
    end = 0
    for interval in ranges:
        if not isinstance(interval, list) or len(interval) != 2:
            return None
        first, last = interval
        if type(first) is not int or type(last) is not int or not end < first <= last <= count:
            return None
        end = last
    return ranges, scope["ocr_if_needed"], scope.get("evidence", False)


def _coverage(path, count, document_format, scope, deadline):
    from processor.ocr import read_document

    ranges, ocr_if_needed, *options = scope
    result = read_document(
        path, pages=(page for first, last in ranges for page in range(first, last + 1)),
        ocr_if_needed=ocr_if_needed, deadline=deadline,
    )
    metadata = {
        "format": document_format, "page_count": count,
        "pages_read": result.pages_read, "partial": result.partial,
        "characters": result.characters, "estimated_tokens": result.estimated_tokens,
        "limits": result.limits, "cause": result.interruption or "complete",
        "details_truncated": len(result.pages) > MAX_PAGE_DETAILS,
        "pages": [
            {"number": page.number, "cause": page.cause, "method": page.method, "quality": page.quality}
            for page in result.pages[:MAX_PAGE_DETAILS]
        ],
    }
    if options and options[0]:
        # read_document already enforces 100,000 characters / 25,000 estimated
        # tokens across the authorized selection. No unselected page is sent.
        metadata["evidence_pages"] = [
            {"number": page.number, "text": page.text} for page in result.pages if page.read
        ]
    return metadata


def _stage(stream, path, length, digest):
    received = 0
    with path.open("xb", buffering=0) as target:
        while received < length:
            chunk = stream.read(min(65536, length - received))
            if not chunk:
                break
            pending = memoryview(chunk)
            while pending:
                written = target.write(pending)
                if not written:
                    raise OSError(errno.ENOSPC, "Temporary write stalled")
                pending = pending[written:]
            digest.update(chunk)
            received += len(chunk)
    return received


def receive(stream, *, peer, deadline):
    with _io_deadline(deadline):
        header = stream.read(HEADER.size)
    if len(header) != HEADER.size:
        return
    identity, length = HEADER.unpack(header)
    received = 0
    digest = hashlib.sha256()
    status = 1  # Invalid or incomplete transfer.
    inspected = False
    result = None
    if length <= MAX_BYTES:
        try:
            attempt_id = UUID(bytes=identity).hex
            with _attempt_lease(attempt_id, peer), TemporaryDirectory(prefix=f"{attempt_id}-", dir="/tmp") as work:
                path = Path(work) / "input"
                with _io_deadline(deadline):
                    received = _stage(stream, path, length, digest)
                    command = stream.read(1) if received == length else b""
                    committed = command == b"C" and not stream.read(1)
                if committed:
                    status = 0
                elif command == b"P":
                    info = _run_operation(peer, path, "inspect", deadline=deadline)
                    with _io_deadline(deadline):
                        stream.write(RESULT.pack(identity, 0, received, digest.digest()))
                        _send_frame(stream, info)
                        inspected = True
                        scope = _receive_scope(stream, info["page_count"] or 0)
                    if scope is not None and info["cause"] == "ready":
                        result = _run_operation(
                            peer, path, "extract", deadline=deadline, arguments={**info, "scope": scope},
                        )
        except TimeoutError:
            if inspected:
                result = {"cause": "timeout"}
            else:
                return
        except OSError as exc:
            if exc.errno not in (errno.ENOSPC, errno.ENOMEM, errno.EFBIG):
                raise
            if inspected:
                result = {"cause": "memory_limit" if exc.errno == errno.ENOMEM else "space_limit"}
            else:
                status = 2 if exc.errno != errno.ENOMEM else 3
        except MemoryError:
            if inspected:
                result = {"cause": "memory_limit"}
            else:
                status = 3
    if inspected:
        # Cleanup completes before the final metadata or EOF reaches the worker.
        if result is not None:
            _send_frame(stream, result)
    else:
        stream.write(RESULT.pack(identity, status, received, digest.digest()))
        stream.flush()


def main():
    # The isolated entry point uses -I. Add only its own image directory for imports.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    if len(sys.argv) > 1:
        operation, filename, deadline = sys.argv[1:]
        _child_operation(operation, Path(filename), float(deadline))
        return
    _adopt_tool_processes()
    ENDPOINT.unlink(missing_ok=True)
    # Each processor has its own private socket volume. An earlier container
    # may have died while its volume was still mounted by the worker.
    for lease in ENDPOINT.parent.glob("*.active"):
        lease.unlink()
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(ENDPOINT))
        listener.listen(1)
        try:
            connection, _ = listener.accept()
        finally:
            ENDPOINT.unlink(missing_ok=True)
    deadline = monotonic() + PROCESS_SECONDS
    signal.signal(signal.SIGALRM, _io_timeout)
    connection.settimeout(PROCESS_SECONDS)
    peer = select.poll()
    peer.register(connection, select.POLLHUP | select.POLLERR)
    with connection, connection.makefile("rwb") as stream:
        try:
            stream.write(b"R")
            stream.flush()
            receive(stream, peer=peer, deadline=deadline)
        except (BrokenPipeError, ConnectionResetError, TimeoutError, _PeerClosed, _OperationFailed):
            pass


if __name__ == "__main__":
    main()
