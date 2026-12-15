"""Registered worker task for a single inventory page."""

from contextlib import contextmanager

from django.conf import settings
from django.db import connections, transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables
from procrastinate.contrib.django import app

from .access import ApprovedRead, authorize_metadata_read
from .connectors import grayhatwarfare
from .connectors.contracts import PagePosition, PageReason, PageResult
from .models import SearchCoverage, SearchRun, SearchRunQuery, SearchRunStatus
from .persistence import persist_page
from .runner import _PageRead, _begin_page, _record_retry_outcome, _update_coverage, next_pending_query
from .services import _enqueue_pending_page, process_search_page


_PENDING_REQUEST_PREFIX = "request_in_progress:"


@app.task(name="inventory.run_search_page", queue="inventory")
def run_search_page(
    *,
    search_run_id: int,
    query_id: int,
    expected_position: PagePosition | None,
    expected_request_count: int,
) -> None:
    reader = settings.INVENTORY_PAGE_READER
    if reader is not None and not settings.INVENTORY_REAL_ENABLED:
        process_search_page(
            search_run_id=search_run_id,
            query_id=query_id,
            expected_position=expected_position,
            expected_request_count=expected_request_count,
            read_page=reader,
        )
        return

    _run_metadata_delivery(search_run_id, query_id, expected_position, expected_request_count)


@sensitive_variables()
def _run_metadata_delivery(
    search_run_id: int,
    query_id: int,
    expected_position: PagePosition | None,
    expected_request_count: int,
) -> None:
    using = settings.PROCRASTINATE_DATABASE_ALIAS
    marker = f"{_PENDING_REQUEST_PREFIX}{expected_request_count}"
    with _lock_metadata_delivery(search_run_id, using=using):
        reserved = _reserve_metadata_request(
            search_run_id, query_id, expected_position, expected_request_count, marker, using=using
        )
        if reserved is None:
            return

        read, access = reserved
        page = grayhatwarfare.read_page(
            read.request,
            token=access.token,
            limit=access.scope.page_limit,
            buckets=access.scope.bucket_filter,
            expected_storage=access.storage,
        )
        _commit_metadata_page(search_run_id, read, page, using=using)


@contextmanager
def _lock_metadata_delivery(search_run_id: int, *, using: str):
    # A session lock serializes deliveries across the reservation commit and the HTTP read.
    connection = connections[using]
    lock_name = f"inventory.metadata:{search_run_id}"
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", [lock_name])
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", [lock_name])


@sensitive_variables()
def _reserve_metadata_request(
    search_run_id: int,
    query_id: int,
    position: PagePosition | None,
    expected_request_count: int,
    marker: str,
    *,
    using: str,
) -> tuple[_PageRead, ApprovedRead] | None:
    # The outermost commit makes the attempt visible before the connector can send anything.
    with transaction.atomic(using=using, durable=True):
        run = (
            SearchRun.objects.using(using).select_related("company_source")
            .select_for_update(of=("self",)).filter(pk=search_run_id).first()
        )
        if run is None or run.status not in (
            SearchRunStatus.QUEUED, SearchRunStatus.RUNNING, SearchRunStatus.WAITING_RETRY,
        ):
            return None

        # A redelivery can finish an interrupted request, with a new charge. Once
        # the page or retry commits, the runner replaces this marker with its outcome.
        if (
            run.status == SearchRunStatus.RUNNING
            and run.reason_code.startswith(_PENDING_REQUEST_PREFIX)
        ):
            if run.reason_code != marker:
                return None
        elif run.request_count != expected_request_count:
            return None

        query = next_pending_query(run)
        if query is None or (query.pk, query.position) != (query_id, position):
            return None
        if query.next_retry_at is not None and query.next_retry_at > timezone.now():
            return None
        if run.status == SearchRunStatus.WAITING_RETRY and query.next_retry_at is None:
            return None

        access = authorize_metadata_read(run, query, using=using)
        if isinstance(access, PageReason):
            _pause_without_request(run, query, access)
            return None

        read = _begin_page(run.pk, use_retry_policy=True)
        if read is None:
            return None
        run.reason_code = marker
        run.reason_detail = "A metadata request was reserved and its result is pending."
        run.save(update_fields=("reason_code", "reason_detail"))
        return read, access


def _pause_without_request(run: SearchRun, query: SearchRunQuery, reason: PageReason) -> None:
    query.coverage = SearchCoverage.RESTRICTED
    query.reason_code = reason.code.value
    query.reason_detail = reason.detail
    query.next_retry_at = None
    query.save(update_fields=("coverage", "reason_code", "reason_detail", "next_retry_at"))
    run.status = SearchRunStatus.PAUSED
    _update_coverage(run)


def _commit_metadata_page(search_run_id: int, read: _PageRead, page: PageResult, *, using: str) -> None:
    if page.request != read.request:
        raise ValueError("The reader returned a result for a different page request.")
    with transaction.atomic(using=using):
        run = SearchRun.objects.using(using).select_for_update().get(pk=search_run_id)
        if run.status != SearchRunStatus.RUNNING or run.request_count != read.request_count:
            return

        query = next_pending_query(run)
        if query is None or (query.pk, query.position, query.pages_processed) != (
            read.query_id, read.request.position, read.pages_processed,
        ):
            return

        persist_page(query.pk, page, expected_pages_processed=read.pages_processed)
        _record_retry_outcome(run, query, page.reason)
        _update_coverage(run)
        if run.status in (SearchRunStatus.RUNNING, SearchRunStatus.WAITING_RETRY):
            _enqueue_pending_page(run, using=using)
