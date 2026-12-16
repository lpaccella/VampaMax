"""Compare the exhausted result sets of a configured inventory query."""

import json
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from itertools import batched

from django.conf import settings
from django.db.models import Exists, OuterRef

from companies.models import Source

from .access import ApprovedScope
from .connectors.contracts import PageCoverage, PageResult
from .models import AbsenceComparison, QueryAbsence, SearchCoverage, SearchRunQuery


@dataclass(frozen=True, kw_only=True)
class ScopedPageResult(PageResult):
    """Optional scope evidence for an injected reader with an explicit search scope."""

    scope_key: str


def _scope_fingerprint(query: SearchRunQuery, page: PageResult) -> str:
    run = query.search_run
    source = run.company_source
    if run.reason_code.startswith("request_in_progress:"):
        # The worker authorizes and reads under the same process configuration.
        # The reservation marker excludes the injected runner from this path.
        if not settings.INVENTORY_REAL_ENABLED or source.source != Source.GRAYHATWARFARE:
            return ""
        scope = next(
            (scope for scope in ApprovedScope.from_settings()
             if (scope.company_id, scope.company_query_id, scope.effective_query)
             == (source.company_id, query.company_query_id, query.effective_query)),
            None,
        )
        if scope is None or scope.account_alias is None:
            return ""
        identity = (
            "grayhatwarfare",
            scope.account_alias,
            scope.bucket_filter,
            scope.storage_type,
            scope.bucket,
            scope.path,
            scope.page_limit,
            scope.max_offset,
        )
    elif isinstance(page, ScopedPageResult) and page.scope_key.strip():
        identity = ("injected", page.scope_key)
    else:
        return ""
    return sha256(json.dumps(identity).encode()).hexdigest()


def record_page_scope(query: SearchRunQuery, page: PageResult) -> None:
    """Keep scope proof only while every accepted page has the same scope."""
    if page.coverage == PageCoverage.FAILED:
        return
    fingerprint = _scope_fingerprint(query, page)
    if query.pages_processed == 0:
        initial_position = 0 if query.search_run.company_source.source == Source.GRAYHATWARFARE else None
        query.scope_fingerprint = fingerprint if page.request.position == initial_position else ""
    elif query.scope_fingerprint != fingerprint:
        query.scope_fingerprint = ""


def record_absences(query: SearchRunQuery, *, recorded_at: datetime) -> None:
    """Record missing results and their evidence while the query row is locked."""
    previous = (
        SearchRunQuery.objects.filter(
            search_run__company_source_id=query.search_run.company_source_id,
            search_run_id__lt=query.search_run_id,
            company_query_id=query.company_query_id,
            coverage__in=(SearchCoverage.COMPLETE, SearchCoverage.EMPTY),
        )
        .order_by("-search_run_id")
        .first()
    )
    if not query.scope_fingerprint or previous is not None and (
        previous.effective_query != query.effective_query
        or previous.scope_fingerprint != query.scope_fingerprint
    ):
        comparison = AbsenceComparison.INSUFFICIENT
    elif previous is None:
        comparison = AbsenceComparison.NO_BASELINE
    else:
        comparison = AbsenceComparison.COMPARABLE
        seen = query.observations.filter(resource_id=OuterRef("resource_id"))
        missing = previous.observations.filter(~Exists(seen)).values_list("pk", flat=True)
        for batch in batched(missing.iterator(), 1000):
            QueryAbsence.objects.bulk_create(
                QueryAbsence(
                    search_run_query=query, previous_observation_id=observation_id, recorded_at=recorded_at
                )
                for observation_id in batch
            )
    query.absence_comparison = comparison
    query.comparison_query = previous
