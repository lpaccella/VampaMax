"""Page approval is scoped to the counted bytes and distinct from origin permission."""

from dataclasses import dataclass
import re

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .downloads import create_attempt, run_attempt
from .models import ContentRequest, DownloadAttempt, PageDecision


Action = PageDecision.Action


@dataclass(frozen=True)
class PageScope:
    ranges: tuple
    ocr_if_needed: bool

    def pages(self):
        for first, last in self.ranges:
            yield from range(first, last + 1)


def _selection(text, count):
    intervals = []
    for part in text.split(","):
        match = re.fullmatch(r"\s*([0-9]{1,10})(?:\s*-\s*([0-9]{1,10}))?\s*", part)
        if not match:
            raise ValidationError("Enter page numbers or inclusive ranges separated by commas.")
        first = int(match[1])
        last = int(match[2] or match[1])
        if not 1 <= first <= last <= count:
            raise ValidationError(f"Choose pages between 1 and {count} in ascending ranges.")
        intervals.append((first, last))
    merged = []
    for first, last in sorted(intervals):
        if merged and first <= merged[-1][1] + 1:
            merged[-1][1] = max(last, merged[-1][1])
        else:
            merged.append([first, last])
    return merged


@transaction.atomic
def decide_pages(*, company_id, request_id, decision_id, action, selection="", ocr_if_needed=False):
    request = ContentRequest.objects.select_for_update().get(pk=request_id, company_id=company_id)
    decision = PageDecision.objects.select_for_update(of=("self",)).select_related("attempt").get(
        pk=decision_id, attempt__request=request
    )
    if request.status == ContentRequest.Status.REJECTED or decision.attempt.state != DownloadAttempt.State.COMPLETE:
        raise ValidationError("This download is unavailable for a page decision.")
    if action not in (Action.ALL, Action.SELECT, Action.DISCARD):
        raise ValidationError("Choose a page decision.")
    if selection.strip() and action != Action.SELECT:
        raise ValidationError("Use the selected pages option when entering page numbers.")
    ranges = _selection(selection, decision.page_count) if action == Action.SELECT else []
    ocr_if_needed = action != Action.DISCARD and ocr_if_needed
    if decision.action != Action.PENDING:
        if (decision.action, decision.ranges, decision.ocr_if_needed) != (action, ranges, ocr_if_needed):
            raise ValidationError("This page decision has already been recorded.")
        return decision
    decision.action = action
    decision.ranges = ranges
    decision.ocr_if_needed = ocr_if_needed
    decision.decided_at = timezone.now()
    if action != Action.DISCARD:
        decision.refetch = create_attempt(company_id=company_id, request_id=request_id)
    decision.save(update_fields=["action", "ranges", "ocr_if_needed", "decided_at", "refetch"])
    return decision


async def run_page_attempt(*, company_id, attempt_id, inspect_pages, process_pages,
                           size_exception_for_attempt=None):
    """Run a fresh permission-gated transfer. Processor callbacks operate on the staged response.

    inspect_pages returns the isolated reader's count-only DocumentInfo. process_pages
    applies remaining authorizations and processes only the supplied one-based scope.
    """
    waiting = False

    async def consume(response):
        nonlocal waiting
        info = await inspect_pages(response)
        if info.cause != "ready" or type(info.page_count) is not int or info.page_count < 0:
            raise ValidationError("A readable document with a known page count is required.")
        count = info.page_count
        previous = await PageDecision.objects.filter(
            refetch_id=attempt_id, attempt__request__company_id=company_id
        ).afirst()
        if previous:
            if previous.sha256 != response.sha256 or previous.page_count != count:
                raise ValidationError("The retrieved document differs from the counted version.")
            ranges = previous.ranges if previous.action == Action.SELECT else [(1, count)]
            scope = PageScope(tuple(map(tuple, ranges)), previous.ocr_if_needed)
        elif count >= 10:
            # Close before publishing the decision, including named auto-deleting temporaries.
            response.file.close()
            await PageDecision.objects.acreate(attempt_id=attempt_id, page_count=count, sha256=response.sha256)
            waiting = True
            return
        else:
            scope = PageScope(((1, count),), True)
        response.file.seek(0)
        await process_pages(response, scope)

    state = await run_attempt(company_id=company_id, attempt_id=attempt_id, consume=consume,
                              size_exception_for_attempt=size_exception_for_attempt)
    return "awaiting_pages" if waiting else state
