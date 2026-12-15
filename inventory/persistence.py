"""Commit a normalized storage page and its checkpoint together."""

from collections.abc import Collection
from datetime import datetime

from django.db import transaction
from django.utils import timezone

from .connectors.contracts import NormalizedReference, PageCoverage, PageResult
from .models import (
    AttributionConfidence,
    Observation,
    Provenance,
    Resource,
    SearchCoverage,
    SearchRunQuery,
)


@transaction.atomic
def persist_page(
    query_id: int,
    page: PageResult,
    *,
    expected_pages_processed: int,
    observed_at: datetime | None = None,
    confirmed_references: Collection[NormalizedReference] = (),
) -> bool:
    """Apply a page read at the given query checkpoint, returning whether it was applied.

    The caller captures the page count when building the request. This also
    distinguishes reads at a position reused by the provider or by a retry.
    Restricted pages keep their usable references at the pending position.
    Failed reads only record the reason and leave the page count untouched.
    Confirmations supplied by the caller concern the relationship of the exact
    reference to this investigation. The publisher and evidence are stored as given.
    """
    query = (
        SearchRunQuery.objects.select_related("search_run__company_source")
        .select_for_update(of=("self",))
        .get(pk=query_id)
    )
    company_source = query.search_run.company_source
    if (page.request.source_id, page.request.effective_query) != (
        company_source.source,
        query.effective_query,
    ):
        raise ValueError("The page source and effective query must match the run query.")

    if (
        query.position != page.request.position
        or query.pages_processed != expected_pages_processed
        or query.coverage in (SearchCoverage.COMPLETE, SearchCoverage.EMPTY)
    ):
        return False

    reason_code = page.reason.code.value if page.reason else ""
    reason_detail = page.reason.detail if page.reason else ""
    if page.coverage == PageCoverage.FAILED and (
        query.coverage, query.reason_code, query.reason_detail
    ) == (SearchCoverage.FAILED, reason_code, reason_detail):
        return False

    if observed_at is None:
        observed_at = timezone.now()
    # Concurrent queries take any shared resource locks in the same order.
    for reference in sorted(page.references, key=_storage_key):
        query.reference_count += _persist_reference(
            query, reference, observed_at, reference in confirmed_references
        )

    if page.coverage != PageCoverage.FAILED:
        query.pages_processed += 1
    if page.coverage in (PageCoverage.PARTIAL, PageCoverage.COMPLETE, PageCoverage.EMPTY):
        query.position = page.next_position
    query.coverage = page.coverage.value
    if page.coverage == PageCoverage.EMPTY and query.reference_count:
        query.coverage = SearchCoverage.COMPLETE
    query.reason_code = reason_code
    query.reason_detail = reason_detail
    query.save(
        update_fields=(
            "position",
            "pages_processed",
            "reference_count",
            "coverage",
            "reason_code",
            "reason_detail",
        )
    )
    return True


def _storage_key(reference: NormalizedReference) -> tuple[str, str, str]:
    storage = reference.storage
    if storage is None or not all((storage.storage_type, storage.bucket, storage.path)):
        raise ValueError("A reference requires an exact storage identity.")
    return storage.storage_type, storage.bucket, storage.path


def _persist_reference(
    query: SearchRunQuery,
    reference: NormalizedReference,
    observed_at: datetime,
    relationship_confirmed: bool,
) -> bool:
    storage_type, bucket, path = _storage_key(reference)
    resource, created = Resource.objects.get_or_create(
        company_source_id=query.search_run.company_source_id,
        storage_type=storage_type,
        bucket=bucket,
        path=path,
        defaults={"first_detected_at": observed_at, "last_observed_at": observed_at},
    )
    if not created:
        Resource.objects.filter(pk=resource.pk, last_observed_at__lt=observed_at).update(
            last_observed_at=observed_at
        )

    # Each query keeps its original observation and provenance for this resource.
    observation, created = Observation.objects.get_or_create(
        resource=resource,
        search_run_query=query,
        defaults={
            "observed_at": observed_at,
            "name": reference.name,
            "size_bytes": reference.size_bytes,
            "published_at": reference.published_at,
            "modified_at": reference.modified_at,
            "captured_at": reference.captured_at,
            "publisher": reference.publisher,
            "attribution_evidence": list(reference.attribution_evidence),
            "attribution_confidence": (
                AttributionConfidence.CONFIRMED
                if relationship_confirmed and any(item.strip() for item in reference.attribution_evidence)
                else AttributionConfidence.UNCONFIRMED
            ),
        },
    )
    Provenance.objects.get_or_create(
        observation=observation,
        defaults={
            "url": reference.url,
            "provider_id": reference.provider_id,
            "provider_bucket_id": reference.provider_bucket_id,
        },
    )
    return created
