"""Project durable attempt evidence into metadata safe for the resource history."""

import re
from types import SimpleNamespace

from .downloads import transfer_record
from .models import DownloadAttempt, PageDecision


State = DownloadAttempt.State
Action = PageDecision.Action

_STATES = {
    State.READY: "Queued",
    State.RUNNING: "In progress",
    State.WAITING: "Awaiting download permission",
    State.COMPLETE: "Download complete",
    State.FAILED: "Failed",
    State.REJECTED: "Rejected",
}
_CAUSES = {
    "absolute_limit": "The absolute download size limit was exceeded.",
    "size_decision_required": "The download exceeds the ordinary size limit and requires approval.",
    "protected": "The document is encrypted or protected.",
    "unsupported": "The format is unsupported. Supported formats are PDF, PNG and JPEG.",
    "corrupt": "The document could not be read.",
    "transport_failed": "The download failed.",
    "consumer_failed": "Content processing failed.",
    "interrupted": "The attempt was interrupted before its outcome was recorded.",
    "cancelled": "The attempt was cancelled.",
    "version_changed": "The retrieved document differs from the version used for the page decision.",
    "timeout": "The time limit was reached.",
    "memory_limit": "The processor memory limit was reached.",
    "space_limit": "The processor temporary storage limit was reached.",
    "size_limit": "The file exceeded the processor size limit.",
    "length_mismatch": "The processor transfer length did not match.",
    "identity_mismatch": "The processor returned a receipt for a different attempt.",
    "invalid_result": "The processor returned an invalid result.",
    "processor_disconnected": "The processor connection ended before a result was received.",
    "page_scope_limit": "The selected page ranges exceeded the processor transfer limit.",
    "ocr_failed": "OCR failed.",
    "rejected": "The owner rejected the download request.",
    "awaiting_pages": "A page decision is required before processing.",
}
_PAGE_CAUSES = {
    "read": "Read",
    "truncated": "Read up to the text limit",
    "illegible": "Illegible — no readable words",
    "insufficient_native_text": "No usable native text",
    "limit_reached": "Skipped after the text limit",
    "not_processed": "Processing stopped before this page",
    **{code: _CAUSES[code] for code in ("corrupt", "timeout", "memory_limit", "space_limit", "ocr_failed")},
}
_METHODS = {"native": "Native text", "ocr": "OCR"}
_QUALITIES = {"low": "Low confidence", "unknown": "Unknown confidence"}
_FORMATS = {"pdf": "PDF", "png": "PNG", "jpeg": "JPEG"}
_LIMITS = {"characters": "Character limit reached", "estimated_tokens": "Estimated token limit reached"}


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _label(labels, code, default=""):
    return labels.get(code, default) if isinstance(code, str) else default


def _count(value):
    return value if type(value) is int and value >= 0 else None


def _fingerprint(value):
    return value if isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) else ""


def _record(attempt):
    try:
        return _mapping(transfer_record(attempt))
    except (ValueError, RecursionError):
        return {}


def _pages(coverage, total):
    rows = coverage.get("pages")
    if not isinstance(rows, list) or total is None:
        return []
    pages = []
    for row in rows:
        row = _mapping(row)
        number = _count(row.get("number"))
        if number is not None and 1 <= number <= total:
            pages.append({
                "number": number,
                "method": _label(_METHODS, row.get("method"), "—"),
                "reason": _label(_PAGE_CAUSES, row.get("cause"), "Result unavailable"),
                "quality": _label(_QUALITIES, row.get("quality")),
            })
    return pages


def _selection(decision, automatic):
    if decision is None:
        return "All pages (automatic)" if automatic else ""
    if decision.action == Action.ALL:
        return "All pages"
    if decision.action != Action.SELECT or not isinstance(decision.ranges, list):
        return ""
    ranges = []
    for interval in decision.ranges:
        if not isinstance(interval, list) or len(interval) != 2:
            continue
        first, last = map(_count, interval)
        if first is not None and last is not None and 1 <= first <= last <= decision.page_count:
            ranges.append(str(first) if first == last else f"{first}–{last}")
    return ", ".join(ranges)


def _status(attempt, counted, cause, partial, has_coverage):
    state = attempt.state
    if state == State.COMPLETE and counted:
        if counted.action == Action.DISCARD:
            return "Discarded", "The owner discarded the document after counting pages."
        if counted.action == Action.PENDING:
            return "Awaiting page decision", _CAUSES["awaiting_pages"]
        return "Page decision recorded", "Processing requires a new download."
    if state == State.WAITING and cause == "size_decision_required":
        return "Awaiting size approval", _CAUSES[cause]
    if state == State.FAILED and cause in ("protected", "unsupported"):
        return ("Protected document" if cause == "protected" else "Unsupported format"), _CAUSES[cause]
    if state == State.COMPLETE and has_coverage:
        return ("Partial coverage" if partial else "Processing complete"), ""
    if state == State.REJECTED:
        return _STATES[state], _CAUSES["rejected"]
    fallback = "No recorded cause is available." if state == State.FAILED else ""
    return _STATES.get(state, "Unknown status"), _label(_CAUSES, cause, fallback)


def _history_entry(attempt):
    record = _record(attempt)
    workflow = _mapping(record.get("workflow"))
    coverage = _mapping(workflow.get("coverage"))
    cause = workflow.get("cause") or record.get("cause")
    counted = getattr(attempt, "page_decision", None)
    authorization = getattr(attempt, "authorized_pages", None)
    if authorization and authorization.attempt.request_id != attempt.request_id:
        authorization = None
    decision = counted or authorization
    total = _count(coverage.get("page_count"))
    read = _count(coverage.get("pages_read"))
    if counted:
        total, read = counted.page_count, 0
    elif authorization and total is None and attempt.state in (State.READY, State.RUNNING, State.WAITING):
        total = authorization.page_count
    if total is not None and read is not None and read > total:
        read = None
    partial = coverage.get("partial") is True
    state, reason = _status(attempt, counted, cause, partial, read is not None)
    sha256 = _fingerprint(record.get("sha256"))
    if not sha256 and counted:
        sha256 = _fingerprint(counted.sha256)
    limits = coverage.get("limits")
    return SimpleNamespace(
        id=attempt.pk, request_id=attempt.request_id,
        observation_id=attempt.request.provenance.observation_id,
        provenance_id=attempt.request.provenance_id, requested_at=attempt.request.requested_at,
        created_at=attempt.created_at, counted_at=decision.counted_at if decision else None,
        decided_at=decision.decided_at if decision else None, sha256=sha256,
        state=state, reason=reason, format=_label(_FORMATS, coverage.get("format")),
        selection=_selection(decision, bool(coverage) and total is not None),
        ocr_if_needed=decision.ocr_if_needed if decision and decision.action in (Action.ALL, Action.SELECT) else None,
        page_count=total, pages_read=read, pages=_pages(coverage, total), partial=partial,
        details_truncated=coverage.get("details_truncated") is True,
        limits=[label for code, label in _LIMITS.items() if isinstance(limits, list) and code in limits],
    )


def resource_attempt_history(resource, observation_ids):
    attempts = DownloadAttempt.objects.filter(
        request__company_id=resource.company_source.company_id,
        request__resource_id=resource.pk,
        request__provenance__observation_id__in=observation_ids,
    ).select_related(
        "request__provenance", "page_decision", "authorized_pages__attempt",
    ).order_by("-created_at", "-pk")
    return [_history_entry(attempt) for attempt in attempts]
