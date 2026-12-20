"""Inspect a staged file without interpreting page contents or invoking OCR."""

from contextlib import contextmanager
from dataclasses import dataclass
import logging
from pathlib import Path
import struct
from zlib import crc32

from pypdf import PdfReader
from pypdf.errors import FileNotDecryptedError, PyPdfError


# Parser diagnostics can quote input bytes. Only our structured causes leave the reader.
_pdf_logger = logging.getLogger("pypdf")
_pdf_logger.addHandler(logging.NullHandler())
_pdf_logger.propagate = False

PDF_ERRORS = (PyPdfError, ValueError, AttributeError, KeyError, IndexError, TypeError, OverflowError,
              RecursionError, struct.error)
PNG = b"\x89PNG\r\n\x1a\n"


class _DocumentReader(PdfReader):
    # pypdf 7.4 calls this hook when its parsed trailer references /Encrypt.
    # Stop before it initializes a cipher or tries the empty user password.
    def _handle_encryption(self, password):
        raise FileNotDecryptedError("Protected document")


@dataclass(frozen=True)
class DocumentInfo:
    format: str
    page_count: int | None
    cause: str


def _png_header(stream):
    stream.seek(8)
    header = stream.read(25)
    if len(header) != 25 or header[:8] != b"\0\0\0\rIHDR":
        return None
    width, height = struct.unpack_from(">II", header, 8)
    if not width or not height or crc32(header[4:21]) != int.from_bytes(header[21:], "big"):
        return None
    has_data = False
    # Skip compressed pixels; only the chunk boundaries are needed for inspection.
    while chunk := stream.read(8):
        if len(chunk) != 8:
            break
        size, kind = struct.unpack(">I4s", chunk)
        if kind == b"IEND":
            if has_data and size == 0 and stream.read(4) == b"\xaeB`\x82":
                return width, height
            break
        has_data |= kind == b"IDAT" and size > 0
        stream.seek(size + 4, 1)
    return None


def _jpeg_header(stream):
    stream.seek(2)
    dimensions = None
    while stream.read(1) == b"\xff":
        marker = stream.read(1)
        while marker == b"\xff":
            marker = stream.read(1)
        raw_size = stream.read(2)
        if len(raw_size) != 2:
            break
        size = int.from_bytes(raw_size, "big")
        if size < 2:
            break
        if marker == b"\xda":  # Start of scan. Leave raster decoding to OCR.
            if dimensions is None or size < 6 or len(stream.read(size - 2)) != size - 2:
                break
            stream.seek(-2, 2)
            return dimensions if stream.read(2) == b"\xff\xd9" else None
        if marker and 0xC0 <= marker[0] <= 0xCF and marker[0] not in (0xC4, 0xC8, 0xCC):
            frame = stream.read(size - 2)
            if len(frame) < 6 or len(frame) != size - 2:
                break
            height, width = struct.unpack_from(">HH", frame, 1)
            dimensions = (width, height) if width and height else None
        else:
            stream.seek(size - 2, 1)
    return None


_IMAGE_HEADERS = {"png": _png_header, "jpeg": _jpeg_header}


def image_dimensions(path, format):
    """Return encoded dimensions without decompressing any pixels."""
    with Path(path).open("rb") as stream:
        return _IMAGE_HEADERS[format](stream)


@contextmanager
def open_document(path):
    """Keep the reader and its file local to one operation on the staged input."""
    with Path(path).open("rb") as stream:
        signature = stream.read(8)
        stream.seek(0)
        reader = None
        if signature.startswith(b"%PDF-"):
            try:
                reader = _DocumentReader(stream)
                info = DocumentInfo("pdf", len(reader.pages), "ready")
            except FileNotDecryptedError:
                info = DocumentInfo("pdf", None, "protected")
            except PDF_ERRORS:
                info = DocumentInfo("pdf", None, "corrupt")
        elif signature == PNG or signature.startswith(b"\xff\xd8"):
            fmt = "png" if signature == PNG else "jpeg"
            valid = _IMAGE_HEADERS[fmt](stream) is not None
            info = DocumentInfo(fmt, 1 if valid else None, "ready" if valid else "corrupt")
        else:
            info = DocumentInfo("unknown", None, "unsupported")
        yield info, reader if info.cause == "ready" else None


def inspect_document(path):
    with open_document(path) as (info, _):
        return info
