"""Hand a verified temporary download to one isolated processor."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
import json
import os
import struct
from uuid import UUID

from .temporary import ABSOLUTE_BYTES


SOCKETS = ("/run/processor-a/receive.sock", "/run/processor-b/receive.sock")
HEADER = struct.Struct("!16sQ")
RESULT = struct.Struct("!16sBQ32s")
FRAME = struct.Struct("!I")
MAX_FRAME_BYTES = 1 << 20
PROCESS_SECONDS = 120

_DOCUMENT_FORMATS = ("pdf", "png", "jpeg", "unknown")
_DOCUMENT_CAUSES = ("ready", "corrupt", "protected", "unsupported")
_TOOL_CAUSES = ("corrupt", "timeout", "memory_limit", "space_limit", "ocr_failed")
_PAGE_CAUSES = (
    "read", "truncated", "illegible", "insufficient_native_text", "limit_reached",
    "not_processed", *_TOOL_CAUSES,
)
_LIMITS = ("characters", "estimated_tokens")


class ProcessingError(Exception):
    pass


@dataclass(frozen=True)
class ProcessingResult:
    attempt_id: UUID
    byte_count: int
    sha256: str


@dataclass(frozen=True)
class DocumentInfo:
    format: str
    page_count: int | None
    cause: str


async def _connect():
    # A competing worker may win an accept. Retry only before sending any data.
    while True:
        for path in SOCKETS:
            try:
                reader, writer = await asyncio.open_unix_connection(path)
            except (FileNotFoundError, ConnectionRefusedError, ConnectionResetError):
                continue
            try:
                if await reader.read(1) == b"R":
                    return reader, writer
            except ConnectionResetError:
                pass
            except BaseException:
                writer.close()
                raise
            writer.close()
        await asyncio.sleep(0.1)


@asynccontextmanager
async def _transfer(response, attempt_id, command):
    length = os.fstat(response.file.fileno()).st_size
    if not 0 <= length <= ABSOLUTE_BYTES:
        raise ProcessingError("size_limit")
    try:
        # The deadline also covers counting and any authorized processing.
        async with asyncio.timeout(PROCESS_SECONDS):
            reader, writer = await _connect()
            try:
                response.file.seek(0)
                writer.write(HEADER.pack(attempt_id.bytes, length))
                sent = 0
                async for chunk in response.aiter_bytes():
                    sent += len(chunk)
                    if sent > length:
                        raise ProcessingError("length_mismatch")
                    writer.write(chunk)
                    await writer.drain()
                if sent != length:
                    raise ProcessingError("length_mismatch")
                writer.write(command)
                if command == b"C":
                    writer.write_eof()
                reply = await reader.readexactly(RESULT.size)
                identity, status, count, digest = RESULT.unpack(reply)
                if identity != attempt_id.bytes:
                    raise ProcessingError("identity_mismatch")
                if status in (2, 3):
                    raise ProcessingError("space_limit" if status == 2 else "memory_limit")
                if status or count != sent or digest.hex() != response.sha256:
                    raise ProcessingError("invalid_result")
                yield reader, writer, ProcessingResult(attempt_id, count, digest.hex())
            finally:
                writer.close()
    except TimeoutError:
        raise ProcessingError("timeout") from None
    except (ConnectionError, asyncio.IncompleteReadError):
        raise ProcessingError("processor_disconnected") from None


async def process_response(response, *, attempt_id: UUID):
    """Use the transfer-only handshake to verify a receipt."""
    async with _transfer(response, attempt_id, b"C") as (_, _, receipt):
        return receipt


async def _read_frame(reader):
    size, = FRAME.unpack(await reader.readexactly(FRAME.size))
    if not 0 < size <= MAX_FRAME_BYTES:
        raise ProcessingError("invalid_result")
    try:
        result = json.loads(await reader.readexactly(size))
    except (ValueError, RecursionError):
        raise ProcessingError("invalid_result") from None
    if not isinstance(result, dict):
        raise ProcessingError("invalid_result")
    return result


@asynccontextmanager
async def inspect_response(response, *, attempt_id):
    """Keep the counted file available on its private socket for the page decision."""
    async with _transfer(response, UUID(int=attempt_id), b"P") as (reader, writer, _):
        metadata = await _read_frame(reader)
        fmt, count, cause = (metadata.get(key) for key in ("format", "page_count", "cause"))
        if fmt not in _DOCUMENT_FORMATS or cause not in _DOCUMENT_CAUSES or (
            (type(count) is not int or count < 0) if cause == "ready" else count is not None
        ):
            raise ProcessingError("invalid_result")
        staged = _StagedDocument(DocumentInfo(fmt, count, cause), reader, writer)
        yield staged
        if not staged.processed:
            writer.write_eof()
            if await reader.read(1):
                raise ProcessingError("invalid_result")


@dataclass
class _StagedDocument:
    info: DocumentInfo
    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    processed: bool = False

    async def read_pages(self, scope):
        result = await self._read(scope)
        return _coverage_metadata(result, self.info, scope)

    async def _read(self, scope, *, evidence=False):
        if self.processed:
            raise ProcessingError("invalid_result")
        payload = json.dumps({"ranges": scope.ranges, "ocr_if_needed": scope.ocr_if_needed,
                              "evidence": evidence}).encode("ascii")
        if len(payload) > MAX_FRAME_BYTES:
            raise ProcessingError("page_scope_limit")
        self.writer.write(FRAME.pack(len(payload)) + payload)
        self.writer.write_eof()
        result = await _read_frame(self.reader)
        self.processed = True
        return result

    async def read_evidence(self, scope, consume):
        """Internal bridge for analysis.evidence; never persist or log this frame."""
        result = await self._read(scope, evidence=True)
        pages = []
        try:
            metadata = _coverage_metadata(result, self.info, scope)
            if metadata["cause"] != "complete":
                raise ProcessingError(metadata["cause"])
            pages = result.pop("evidence_pages", None)
            if not isinstance(pages, list) or len(pages) > metadata["pages_read"]:
                raise ProcessingError("invalid_result")
            readable = {page["number"] for page in metadata["pages"]
                        if page["cause"] in ("read", "truncated")}
            seen, total = set(), 0
            for page in pages:
                if (not isinstance(page, dict) or set(page) != {"number", "text"}
                        or type(page["number"]) is not int or page["number"] not in readable
                        or page["number"] in seen or not isinstance(page["text"], str)):
                    raise ProcessingError("invalid_result")
                seen.add(page["number"])
                total += len(page["text"])
                if total > 100_000:
                    raise ProcessingError("invalid_result")
            await consume(metadata, pages)
            return metadata
        finally:
            if isinstance(pages, list):
                for page in pages:
                    if isinstance(page, dict):
                        page.clear()
                pages.clear()
            result.clear()


def coverage_for_storage(coverage):
    """Project known scalar/page codes only, independent of the text bridge."""
    if not isinstance(coverage, dict):
        return None
    safe = {}
    for key in ("page_count", "pages_read", "characters", "estimated_tokens"):
        value = coverage.get(key)
        if value is None or (type(value) is int and value >= 0):
            if key in coverage:
                safe[key] = value
    for key in ("partial", "details_truncated"):
        if type(coverage.get(key)) is bool:
            safe[key] = coverage[key]
    if coverage.get("format") in _DOCUMENT_FORMATS:
        safe["format"] = coverage["format"]
    if coverage.get("cause") in ("complete", *_TOOL_CAUSES):
        safe["cause"] = coverage["cause"]
    if isinstance(coverage.get("limits"), list):
        safe["limits"] = [code for code in _LIMITS if code in coverage["limits"]]
    if isinstance(coverage.get("pages"), list):
        safe["pages"] = []
        for page in coverage["pages"][:8192]:
            if not isinstance(page, dict) or type(page.get("number")) is not int:
                continue
            if (page.get("cause") not in _PAGE_CAUSES or page.get("method") not in (None, "native", "ocr")
                    or page.get("quality") not in (None, "low", "normal", "unknown")):
                continue
            safe["pages"].append({key: page.get(key) for key in ("number", "cause", "method", "quality")})
    return safe


def _coverage_metadata(result, info, scope):
    """Keep only validated metadata, even if a processor returns unexpected fields."""
    cause = result.get("cause")
    if len(result) == 1 and cause in _TOOL_CAUSES:
        raise ProcessingError(cause)
    if cause not in ("complete", *_TOOL_CAUSES):
        raise ProcessingError("invalid_result")
    if result.get("format") != info.format or result.get("page_count") != info.page_count:
        raise ProcessingError("invalid_result")

    selected = sum(last - first + 1 for first, last in scope.ranges)
    fields = {"format": info.format, "page_count": info.page_count, "cause": cause}
    for key, maximum in (("pages_read", selected), ("characters", 100_000), ("estimated_tokens", 25_000)):
        value = result.get(key)
        if type(value) is not int or not 0 <= value <= maximum:
            raise ProcessingError("invalid_result")
        fields[key] = value
    for key in ("partial", "details_truncated"):
        value = result.get(key)
        if type(value) is not bool:
            raise ProcessingError("invalid_result")
        fields[key] = value
    limits = result.get("limits")
    pages = result.get("pages")
    if not isinstance(limits, list) or any(limit not in _LIMITS for limit in limits) or not isinstance(pages, list):
        raise ProcessingError("invalid_result")
    if len(pages) > selected or (not fields["details_truncated"] and len(pages) != selected):
        raise ProcessingError("invalid_result")
    fields["limits"] = limits
    fields["pages"] = []
    for expected, page in zip(scope.pages(), pages):
        if not isinstance(page, dict):
            raise ProcessingError("invalid_result")
        number, reason, method, quality = (page.get(key) for key in ("number", "cause", "method", "quality"))
        if type(number) is not int or number != expected or reason not in _PAGE_CAUSES or (
            method not in (None, "native", "ocr") or quality not in (None, "low", "normal", "unknown")
        ):
            raise ProcessingError("invalid_result")
        if method == "ocr" and not scope.ocr_if_needed:
            raise ProcessingError("invalid_result")
        fields["pages"].append({"number": number, "cause": reason, "method": method, "quality": quality})
    return fields


@dataclass(frozen=True)
class OCRChargeRequest:
    """Identifiers only for a billing simulation; never a remote OCR upload.

    Native extraction and local OCR still run through the isolated processor.
    The optional analysis simulator accounts for selected pages already marked
    as OCR in validated coverage. No document, image, URL or text crosses here.
    """

    attempt_id: int
    model: str
    pages: tuple[int, ...]


def billable_ocr_pages(coverage, scope, *, maximum_pages):
    """Select only explicit, authorized OCR page metadata, never infer from size."""
    if not scope.ocr_if_needed:
        return ()
    if type(maximum_pages) is not int or maximum_pages < 0:
        raise ValueError("An explicit nonnegative OCR page maximum is required.")
    if coverage.get("basis") != "content":
        return ()
    if coverage.get("details_truncated"):
        raise ValueError("Complete page metadata is required for simulated OCR billing.")
    pages = []
    for page in coverage["pages"]:
        if page["method"] != "ocr":
            continue
        number = page["number"]
        if (type(number) is not int or number < 1 or number in pages
                or not any(first <= number <= last for first, last in scope.ranges)):
            raise ValueError("OCR billing requires unique selected page identifiers.")
        pages.append(number)
    if len(pages) > maximum_pages:
        raise ValueError("The OCR page maximum does not cover the selected work.")
    return tuple(pages)
