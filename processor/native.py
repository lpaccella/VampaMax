"""Extract only requested pages; retain text in the caller's attempt memory."""

from dataclasses import dataclass, field

from .documents import DocumentInfo, PDF_ERRORS, open_document


MAX_CHARACTERS = 100_000
MAX_UTF8_BYTES = 25_000 * 4


@dataclass(frozen=True)
class NativePage:
    number: int
    cause: str
    text: str = field(default="", repr=False)


@dataclass(frozen=True)
class NativeResult:
    document: DocumentInfo
    pages: tuple[NativePage, ...]
    characters: int
    utf8_bytes: int
    limits: tuple[str, ...]

    @property
    def estimated_tokens(self):
        return (self.utf8_bytes + 3) // 4


def extract_native(path, *, pages):
    """One-based selections only. Validate the entire selection before reading text."""
    with open_document(path) as (info, reader):
        if info.cause != "ready":
            return NativeResult(info, (), 0, 0, ())
        selected = set()
        for number in pages:
            if type(number) is not int or not 1 <= number <= info.page_count:
                raise ValueError("Invalid page selection")
            selected.add(number)

        results = []
        characters = size = 0
        limits = set()
        for number in sorted(selected):
            if limits:
                results.append(NativePage(number, "limit_reached"))
                continue
            if reader is None:
                results.append(NativePage(number, "insufficient_native_text"))
                continue
            try:
                text = reader.pages[number - 1].extract_text()
                if not any(c.isprintable() and not c.isspace() for c in text):
                    results.append(NativePage(number, "insufficient_native_text"))
                    continue
                remaining = MAX_CHARACTERS - characters
                if len(text) > remaining:
                    limits.add("characters")
                prefix = text[:remaining].encode("utf-8")
                available = MAX_UTF8_BYTES - size
                if len(prefix) > available:
                    limits.add("estimated_tokens")
                    # The byte prefix can end inside its final code point.
                    prefix = prefix[:available]
                kept = prefix.decode("utf-8", errors="ignore")
            except PDF_ERRORS:
                results.append(NativePage(number, "corrupt"))
                continue
            characters += len(kept)
            size += len(kept.encode("utf-8"))
            results.append(NativePage(number, "truncated" if limits else "read", kept))
        return NativeResult(info, tuple(results), characters, size, tuple(sorted(limits)))
