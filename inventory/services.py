"""Start, resume, and advance inventory searches through the PostgreSQL queue."""

from collections.abc import Callable

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from procrastinate.contrib.django.django_connector import DjangoConnector
from procrastinate.manager import JobManager
from procrastinate.tasks import configure_task

from companies.models import CompanySource

from .connectors.contracts import PagePosition, PageRequest, PageResult
from .models import ACTIVE_SEARCH_RUN_STATUSES, SearchRun, SearchRunOrigin, SearchRunStatus
from .runner import (
    create_search_run,
    next_pending_query,
    resume_paused_search,
    run_next_page_with_retry,
)


def start_search(
    company_source_id: int, *, domain_id: int | None = None,
    origin: SearchRunOrigin = SearchRunOrigin.MANUAL,
) -> SearchRun:
    """Snapshot the queries and enqueue the first page of a new search."""
    using = settings.PROCRASTINATE_DATABASE_ALIAS
    with transaction.atomic(using=using):
        source = CompanySource.objects.using(using).select_for_update(no_key=True).get(
            pk=company_source_id
        )
        if source.search_runs.filter(status__in=ACTIVE_SEARCH_RUN_STATUSES).exists():
            raise ValidationError(
                "A search is already active for this company source.", code="active_search"
            )

        run = create_search_run(source.pk, domain_id=domain_id)
        if origin != run.origin:
            run.origin = origin
            run.save(using=using, update_fields=["origin"])
        _enqueue_pending_page(run, using=using)
    return run


def resume_search(search_run_id: int) -> bool:
    """Requeue a paused search at its saved position after its cause is corrected."""
    using = settings.PROCRASTINATE_DATABASE_ALIAS
    with transaction.atomic(using=using):
        if not resume_paused_search(search_run_id):
            return False
        run = SearchRun.objects.using(using).get(pk=search_run_id)
        _enqueue_pending_page(run, using=using)
    return True


def process_search_page(
    *,
    search_run_id: int,
    query_id: int,
    expected_position: PagePosition | None,
    expected_request_count: int,
    read_page: Callable[[PageRequest], PageResult],
) -> None:
    """Consume one current checkpoint and commit its successor with its outcome."""
    using = settings.PROCRASTINATE_DATABASE_ALIAS
    with transaction.atomic(using=using):
        run = SearchRun.objects.using(using).select_for_update().filter(pk=search_run_id).first()
        if run is None or run.request_count != expected_request_count:
            return

        query = next_pending_query(run)
        if query is None or (query.pk, query.position) != (query_id, expected_position):
            return

        # Keep the run locked through the injected read and the continuation commit.
        if run_next_page_with_retry(run.pk, read_page) is not None:
            run.refresh_from_db()
            if run.status in (SearchRunStatus.RUNNING, SearchRunStatus.WAITING_RETRY):
                _enqueue_pending_page(run, using=using)


def _enqueue_pending_page(run: SearchRun, *, using: str) -> None:
    from .tasks import run_search_page

    query = next_pending_query(run)
    assert query is not None, "A runnable search must have a pending query."
    # The worker replaces its app connector with a pool. Use Django's transaction
    # for deferrals from either the web process or a synchronous worker task.
    configure_task(
        name=run_search_page.name,
        job_manager=JobManager(DjangoConnector(alias=using)),
        queue=run_search_page.queue,
        schedule_at=query.next_retry_at,
    ).defer(
        search_run_id=run.pk,
        query_id=query.pk,
        expected_position=query.position,
        expected_request_count=run.request_count,
    )
