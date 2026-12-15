"""Advance one inventory search by reading a single injected page."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max, QuerySet
from django.utils import timezone

from companies.models import CompanySource, Source

from .connectors.contracts import PagePosition, PageReason, PageRequest, PageResult
from .models import SearchCoverage, SearchRun, SearchRunQuery, SearchRunStatus
from .persistence import persist_page
from .queries import prepare_queries
from .retry import decide_retry


_EXHAUSTED_COVERAGE = (SearchCoverage.COMPLETE, SearchCoverage.EMPTY)


@dataclass(frozen=True)
class _PageRead:
    request: PageRequest
    query_id: int
    pages_processed: int
    request_count: int


@transaction.atomic
def create_search_run(company_source_id: int, *, domain_id: int | None = None) -> SearchRun:
    """Create a queued run with the enabled query snapshots in configuration order."""
    company_source = CompanySource.objects.select_related("company").get(pk=company_source_id)
    queries = prepare_queries(company_source.company, company_source.source, domain_id=domain_id)
    if not queries:
        raise ValidationError("The search requires an enabled query.", code="no_enabled_queries")

    run = SearchRun.objects.create(company_source=company_source)
    position = _initial_position(company_source.source)
    SearchRunQuery.objects.bulk_create(
        SearchRunQuery(
            search_run=run,
            company_query_id=query.company_query_id,
            kind=query.kind,
            original_text=query.original_text,
            effective_query=query.effective_query,
            position=position,
        )
        for query in queries
    )
    return run


def next_pending_query(run: SearchRun) -> SearchRunQuery | None:
    """Return the first unfinished query, including the position of a blocked read."""
    return _pending_queries(run).first()


def _pending_queries(run: SearchRun) -> QuerySet[SearchRunQuery]:
    return run.queries.exclude(coverage__in=_EXHAUSTED_COVERAGE).order_by("pk")


def last_complete_at(company_source_id: int) -> datetime | None:
    """Return the latest successful cycle's finish time, including empty cycles."""
    return SearchRun.objects.filter(
        company_source_id=company_source_id,
        status=SearchRunStatus.COMPLETED,
        coverage__in=_EXHAUSTED_COVERAGE,
    ).aggregate(last_finished_at=Max("finished_at"))["last_finished_at"]


def run_next_page(
    search_run_id: int, read_page: Callable[[PageRequest], PageResult]
) -> PageResult | None:
    """Read one pending page using the coverage-only runner."""
    return _run_next_page(search_run_id, read_page, use_retry_policy=False)


def run_next_page_with_retry(
    search_run_id: int, read_page: Callable[[PageRequest], PageResult]
) -> PageResult | None:
    """Process a due page using the retry and pause policy.

    A blocked result persists its checkpoint and policy outcome atomically.
    Calls before the retry instant, during a pause, or after completion return
    without invoking the reader.
    """
    return _run_next_page(search_run_id, read_page, use_retry_policy=True)


@transaction.atomic
def resume_paused_search(search_run_id: int) -> bool:
    """Make a paused search runnable after the caller has corrected its cause."""
    run = SearchRun.objects.select_for_update().get(pk=search_run_id)
    if run.status != SearchRunStatus.PAUSED:
        return False

    query = _pending_queries(run).select_for_update().first()
    if query is None:
        return False

    _clear_retry(query)
    run.status = SearchRunStatus.QUEUED
    run.save(update_fields=("status",))
    return True


def _run_next_page(
    search_run_id: int,
    read_page: Callable[[PageRequest], PageResult],
    *,
    use_retry_policy: bool,
) -> PageResult | None:
    read = _begin_page(search_run_id, use_retry_policy=use_retry_policy)
    if read is None:
        return None

    page = read_page(read.request)
    if page.request != read.request:
        raise ValueError("The reader returned a result for a different page request.")

    with transaction.atomic():
        run = SearchRun.objects.select_for_update().get(pk=search_run_id)
        if run.status != SearchRunStatus.RUNNING or run.request_count != read.request_count:
            return None

        query = run.queries.select_for_update().get(pk=read.query_id)
        if query.coverage in _EXHAUSTED_COVERAGE or (query.position, query.pages_processed) != (
            read.request.position,
            read.pages_processed,
        ):
            return None

        persist_page(query.pk, page, expected_pages_processed=read.pages_processed)
        if use_retry_policy:
            _record_retry_outcome(run, query, page.reason)
        _update_coverage(run)

    return page


@transaction.atomic
def _begin_page(search_run_id: int, *, use_retry_policy: bool) -> _PageRead | None:
    run = (
        SearchRun.objects.select_related("company_source")
        .select_for_update(of=("self",))
        .get(pk=search_run_id)
    )
    waiting = run.status == SearchRunStatus.WAITING_RETRY
    if run.status not in (SearchRunStatus.QUEUED, SearchRunStatus.RUNNING) and not (
        waiting and use_retry_policy
    ):
        return None

    query = next_pending_query(run)
    if query is None:
        _update_coverage(run)
        return None

    now = timezone.now()
    if query.next_retry_at is not None:
        if not use_retry_policy or query.next_retry_at > now:
            return None
    elif waiting:
        return None

    run.status = SearchRunStatus.RUNNING
    if run.started_at is None:
        run.started_at = now
    run.request_count += 1
    run.save(update_fields=("status", "started_at", "request_count"))

    return _PageRead(
        request=PageRequest(
            source_id=run.company_source.source,
            effective_query=query.effective_query,
            position=query.position,
        ),
        query_id=query.pk,
        pages_processed=query.pages_processed,
        request_count=run.request_count,
    )


def _record_retry_outcome(
    run: SearchRun, query: SearchRunQuery, reason: PageReason | None
) -> None:
    if reason is None:
        _clear_retry(query)
        return

    now = timezone.now()
    query.retry_count += 1
    decision = decide_retry(
        reason, source_id=run.company_source.source, failed_attempts=query.retry_count, now=now
    )
    query.next_retry_at = decision.next_retry_at
    query.reason_detail = decision.detail
    query.save(update_fields=("retry_count", "next_retry_at", "reason_detail"))

    run.status = decision.status
    if decision.status == SearchRunStatus.FAILED:
        run.finished_at = now


def _clear_retry(query: SearchRunQuery) -> None:
    if query.retry_count or query.next_retry_at is not None:
        query.retry_count = 0
        query.next_retry_at = None
        query.save(update_fields=("retry_count", "next_retry_at"))


def _initial_position(source_id: str) -> PagePosition | None:
    return 0 if source_id == Source.GRAYHATWARFARE else None


def _update_coverage(run: SearchRun) -> None:
    queries = list(run.queries.order_by("pk"))
    if not queries:
        raise ValidationError("The search does not have any query snapshots.", code="no_run_queries")

    pending = next((query for query in queries if query.coverage not in _EXHAUSTED_COVERAGE), None)
    if pending is None:
        run.status = SearchRunStatus.COMPLETED
        run.coverage = (
            SearchCoverage.COMPLETE if any(query.reference_count for query in queries)
            else SearchCoverage.EMPTY
        )
        run.finished_at = timezone.now()
        run.reason_code = ""
        run.reason_detail = ""
    else:
        # A restriction can be recorded at the initial position without any
        # usable references, so its page count alone is insufficient.
        initial_position = _initial_position(run.company_source.source)
        has_progress = (
            pending.pk != queries[0].pk
            or pending.position != initial_position
            or pending.reference_count > 0
        )
        run.coverage = SearchCoverage.PARTIAL if has_progress else pending.coverage
        run.reason_code = pending.reason_code
        run.reason_detail = pending.reason_detail

    run.save(update_fields=("status", "coverage", "finished_at", "reason_code", "reason_detail"))
