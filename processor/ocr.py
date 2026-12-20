"""Read authorized pages from a staged document inside the isolated processor."""

from dataclasses import dataclass, field
import errno
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile
from time import monotonic

from .documents import DocumentInfo, image_dimensions
from .native import MAX_CHARACTERS, MAX_UTF8_BYTES, extract_native
from .protocol import MAX_BYTES


PROCESSING_SECONDS = 120
PAGE_SECONDS = 30
# An A4 page at 300 dpi fits in this box. Poppler scales before allocating its
# output raster. The grayscale PGM fits in the per-file allowance below.
PDF_RASTER_SIDE = 3508
TOOL_FILE_BYTES = 16 * 1024**2
TOOL_MEMORY_BYTES = 384 * 1024**2  # Leave headroom in the 512 MiB processor.
# Allow working copies and intermediate buffers in Tesseract and Leptonica.
IMAGE_PIXELS = TOOL_MEMORY_BYTES // 24
IMAGE_SIDE = 32767  # Tesseract's signed 16-bit image coordinates.

# Set limits in a fresh interpreter, then replace it with the tool so Python's
# subprocess timeout kills and reaps the actual rasterizer or recognizer.
_LIMITED_EXEC = """
import os
import resource
import sys

resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
for kind, value in ((resource.RLIMIT_AS, int(sys.argv[1])),
                    (resource.RLIMIT_FSIZE, int(sys.argv[2]))):
    resource.setrlimit(kind, (value, value))
os.execvp(sys.argv[3], sys.argv[3:])
"""


@dataclass(frozen=True)
class PageRead:
    number: int
    cause: str
    method: str | None = None
    quality: str | None = None
    text: str = field(default="", repr=False)

    @property
    def read(self):
        return self.cause in ("read", "truncated") and any(
            char.isprintable() and not char.isspace() for char in self.text
        )


@dataclass(frozen=True)
class DocumentRead:
    document: DocumentInfo
    pages: tuple[PageRead, ...]
    characters: int
    utf8_bytes: int
    limits: tuple[str, ...]
    interruption: str | None = None

    @property
    def estimated_tokens(self):
        return (self.utf8_bytes + 3) // 4

    @property
    def pages_read(self):
        return sum(page.read for page in self.pages)

    @property
    def partial(self):
        return self.document.page_count is not None and (
            self.pages_read < self.document.page_count or bool(self.limits) or self.interruption is not None
        )


class _OcrError(Exception):
    """Contains only a structured cause, never a tool diagnostic."""


def _tool_failure(returncode, diagnostics):
    if returncode == -signal.SIGXFSZ or b"file too large" in diagnostics or b"no space left" in diagnostics:
        return "space_limit"
    if any(message in diagnostics for message in (
        b"out of memory", b"cannot allocate memory", b"allocation failed", b"bad_alloc",
        b"failed to allocate", b"calloc fail", b"malloc fail", b"memoryerror",
    )):
        return "memory_limit"
    return "ocr_failed"


def _run_tool(args, output, *, work, deadline):
    fs = os.statvfs(work)
    if fs.f_bavail * fs.f_frsize < 2 * TOOL_FILE_BYTES:
        raise _OcrError("space_limit")
    with TemporaryFile(dir=work) as errors:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise _OcrError("timeout")
        try:
            completed = subprocess.run(
                [sys.executable, "-I", "-c", _LIMITED_EXEC, str(TOOL_MEMORY_BYTES), str(TOOL_FILE_BYTES), *args],
                stdin=subprocess.DEVNULL, stdout=output, stderr=errors, timeout=remaining, cwd=work,
                env={"PATH": os.defpath, "LC_ALL": "C", "OMP_THREAD_LIMIT": "1", "TMPDIR": str(work)},
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise _OcrError("timeout") from None
        if completed.returncode:
            errors.seek(0)
            raise _OcrError(_tool_failure(completed.returncode, errors.read(8192).lower()))


def _recognize(output, *, deadline):
    """Build text in TSV line order and score only words with valid confidence."""
    lines = []
    previous_line = None
    score_sum = score_count = 0
    for raw_row in output:
        if monotonic() >= deadline:
            raise _OcrError("timeout")
        columns = raw_row.decode("utf-8", errors="replace").rstrip("\r\n").split("\t", 11)
        if len(columns) != 12 or columns[0] != "5":
            continue
        word = columns[11].strip()
        if not any(char.isalnum() for char in word):
            continue
        line = columns[1:5]
        if line != previous_line:
            lines.append([])
            previous_line = line
        lines[-1].append(word)
        try:
            score = float(columns[10])
        except ValueError:
            continue
        if 0 <= score <= 100:
            score_sum += score
            score_count += 1
    if not lines:
        return "", None
    quality = "unknown"
    if score_count:
        quality = "low" if score_sum / score_count < 60 else "normal"
    return "\n".join(" ".join(line) for line in lines), quality


def _ocr_page(path, document_format, number, *, deadline):
    if monotonic() >= deadline:
        raise _OcrError("timeout")
    if document_format != "pdf":
        dimensions = image_dimensions(path, document_format)
        if dimensions is None:
            raise _OcrError("corrupt")
        width, height = dimensions
        if max(dimensions) > IMAGE_SIDE or width * height > IMAGE_PIXELS:
            raise _OcrError("memory_limit")

    with TemporaryDirectory(prefix="ocr-") as directory:
        work = Path(directory)
        image = path
        if document_format == "pdf":
            image = work / "raster.pgm"
            with image.open("xb") as raster:
                _run_tool(
                    ["pdftoppm", "-f", str(number), "-l", str(number), "-singlefile", "-cropbox",
                     "-scale-to", str(PDF_RASTER_SIDE), "-gray", str(path)],
                    raster, work=work, deadline=deadline,
                )
            if image.stat().st_size == 0:
                raise _OcrError("ocr_failed")
        with TemporaryFile(dir=work) as output:
            _run_tool(
                ["tesseract", str(image), "stdout", "-l", "spa+eng", "tsv"],
                output, work=work, deadline=deadline,
            )
            output.seek(0)
            return _recognize(output, deadline=deadline)


def _keep_text(text, characters_left, bytes_left, limits):
    if len(text) > characters_left:
        limits.add("characters")
    prefix = text[:characters_left].encode("utf-8")
    if len(prefix) > bytes_left:
        limits.add("estimated_tokens")
    # A byte prefix may end in the middle of a Unicode character.
    return prefix[:bytes_left].decode("utf-8", errors="ignore")


def read_document(path, *, pages, ocr_if_needed, deadline=None):
    """Read an already authorized one-based scope, with native text taking priority.

    The caller supplies its page decision as in content.pages.PageScope. An earlier
    absolute monotonic deadline can include time already spent in the processor.
    """
    processing_deadline = monotonic() + PROCESSING_SECONDS
    if deadline is not None:
        processing_deadline = min(processing_deadline, deadline)
    path = Path(path).absolute()
    if path.stat().st_size > MAX_BYTES:
        return DocumentRead(DocumentInfo("unknown", None, "size_limit"), (), 0, 0, ())

    native = extract_native(path, pages=pages)
    characters, size = native.characters, native.utf8_bytes
    limits = set(native.limits)
    results = []
    interruption = None
    for page in native.pages:
        if page.cause != "insufficient_native_text" or ocr_if_needed is not True:
            method = "native" if page.cause in ("read", "truncated", "corrupt") else None
            results.append(PageRead(page.number, page.cause, method, text=page.text))
            continue
        if interruption is not None:
            results.append(PageRead(page.number, "not_processed"))
            continue
        if characters == MAX_CHARACTERS:
            limits.add("characters")
        if size == MAX_UTF8_BYTES:
            limits.add("estimated_tokens")
        if limits:
            results.append(PageRead(page.number, "limit_reached"))
            continue
        page_deadline = min(processing_deadline, monotonic() + PAGE_SECONDS)
        try:
            text, quality = _ocr_page(path, native.document.format, page.number, deadline=page_deadline)
        except _OcrError as error:
            interruption = str(error)
        except OSError as error:
            interruption = {
                errno.ENOMEM: "memory_limit", errno.ENOSPC: "space_limit", errno.EFBIG: "space_limit",
            }.get(error.errno, "ocr_failed")
        if interruption is not None:
            results.append(PageRead(page.number, interruption, "ocr"))
            continue
        if not text:
            results.append(PageRead(page.number, "illegible", "ocr"))
            continue
        kept = _keep_text(text, MAX_CHARACTERS - characters, MAX_UTF8_BYTES - size, limits)
        characters += len(kept)
        size += len(kept.encode("utf-8"))
        results.append(PageRead(page.number, "truncated" if limits else "read", "ocr", quality, kept))

    return DocumentRead(native.document, tuple(results), characters, size, tuple(sorted(limits)), interruption)
