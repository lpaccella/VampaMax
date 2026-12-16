"""Worker tasks for monitor dispatch and inventory page delivery."""

from contextlib import contextmanager
from datetime import UTC, datetime, time, timedelta

from django.conf import settings
from django.db import connections, transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables
from procrastinate.contrib.django import app

from companies.models import Company, CompanySource

from .access import ApprovedRead, authorize_metadata_read
from .connectors import grayhatwarfare
from .connectors.contracts import PagePosition, PageReason, PageReasonCode, PageResult
from .dispatch import claim_due_cycles, start_pending_participations
from .models import (
    MetadataAccount, MetadataMonthlyUsage, SearchCoverage, SearchRun, SearchRunOrigin, SearchRunQuery,
    SearchRunStatus,
)
from .persistence import persist_page
from .runner import _PageRead, _begin_page, _record_retry_outcome, _update_coverage, next_pending_query
from .services import _enqueue_pending_page, process_search_page


_PENDING_REQUEST_PREFIX = "request_in_progress:"
_LEGACY_ACCOUNT_ALIAS = "_legacy"


@app.periodic(cron=f"* * * * * */{settings.MONITOR_TICK_INTERVAL_SECONDS}")
@app.task(
    name="inventory.monitor_tick",
    queue="maintenance",
    queueing_lock="inventory.monitor_tick",
)
def monitor_tick(timestamp: int) -> None:
    """Claim calendar work, then resume dispatch from persisted participations."""
    batch_size = settings.MONITOR_TICK_BATCH_SIZE
    claim_due_cycles(clock=timezone.now, batch_size=batch_size)
    start_pending_participations(
        batch_size=batch_size, waiting_turn=timestamp // settings.MONITOR_TICK_INTERVAL_SECONDS,
    )


@app.task(name="inventory.run_search_page", queue="inventory")
def run_search_page(
    *,
    search_run_id: int,
    query_id: int,
    expected_position: PagePosition | None,
    expected_request_count: int,
) -> None:
    reader = settings.INVENTORY_PAGE_READER
    if reader is not None and not settings.INVENTORY_REAL_ENABLED and SearchRun.objects.filter(
        pk=search_run_id, origin=SearchRunOrigin.MANUAL,
    ).exists():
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

        if run.origin == SearchRunOrigin.SCHEDULED:
            # The schedule controls lock this same row. Release it before transport.
            company = Company.objects.using(using).select_for_update(no_key=True).get(
                pk=run.company_source.company_id,
            )
            if not company.monitor_active:
                _defer_without_request(
                    run, query, using=using, reason_code="monitor_paused",
                    detail="Scheduled reads are paused for this company.",
                    retry_at=timezone.now() + timedelta(seconds=settings.MONITOR_TICK_INTERVAL_SECONDS),
                )
                return None

        run.company_source = CompanySource.objects.using(using).select_for_update(no_key=True).get(
            pk=run.company_source_id,
        )
        access = authorize_metadata_read(run, query, using=using)
        if isinstance(access, PageReason):
            _pause_without_request(run, query, access)
            return None

        account = _lock_request_account(access, provider=run.company_source.source, using=using)
        if account is None:
            _pause_without_request(run, query, PageReason(
                code=PageReasonCode.ACCESS_DENIED, detail="No monthly limit is configured for the account.",
            ))
            return None

        period_start = timezone.now().astimezone(UTC).date().replace(day=1)
        usage, _ = MetadataMonthlyUsage.objects.using(using).get_or_create(
            account=account, period_start=period_start,
        )
        limit = account.monthly_limit
        if access.scope.account_alias is None:
            limit = min(limit, access.scope.max_requests)
        if usage.request_count >= limit:
            next_period = (period_start.replace(day=28) + timedelta(days=4)).replace(day=1)
            _defer_without_request(
                run, query, using=using, reason_code="account_quota_exhausted",
                detail="The account's UTC calendar month request limit was reached.",
                retry_at=datetime.combine(next_period, time.min, tzinfo=UTC),
            )
            return None

        read = _begin_page(run.pk, use_retry_policy=True)
        if read is None:
            return None
        usage.request_count += 1
        usage.save(using=using, update_fields=["request_count"])
        run.reason_code = marker
        run.reason_detail = "A metadata request was reserved and its result is pending."
        run.save(update_fields=("reason_code", "reason_detail"))
        return read, access


def _lock_request_account(access, *, provider, using):
    accounts = MetadataAccount.objects.using(using).select_for_update()
    if access.scope.account_alias is not None:
        return accounts.filter(provider=provider, alias=access.scope.account_alias).first()
    # Legacy single-sample approvals share a conservative provider-wide monthly ceiling.
    account, _ = accounts.get_or_create(
        provider=provider, alias=_LEGACY_ACCOUNT_ALIAS,
        defaults={"monthly_limit": access.scope.max_requests},
    )
    return account


def _defer_without_request(run, query, *, using, reason_code, detail, retry_at):
    query.reason_code = reason_code
    query.reason_detail = detail
    query.next_retry_at = retry_at
    query.save(update_fields=["reason_code", "reason_detail", "next_retry_at"])
    run.status = SearchRunStatus.WAITING_RETRY
    _update_coverage(run)
    _enqueue_pending_page(run, using=using)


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
        if (
            page.reason is not None
            and page.reason.code == PageReasonCode.ACCESS_DENIED
            and page.reason.http_status in (401, 403)
        ):
            query.reason_code = "credential_rejected"
            query.save(update_fields=["reason_code"])
        _update_coverage(run)
        if run.status in (SearchRunStatus.RUNNING, SearchRunStatus.WAITING_RETRY):
            _enqueue_pending_page(run, using=using)
