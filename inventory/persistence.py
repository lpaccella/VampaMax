"""Commit a normalized storage page and its checkpoint together."""

from collections.abc import Collection
from datetime import datetime
from hashlib import sha256
import json

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from companies.models import CompanySource

from .absence import record_absences, record_page_scope
from .changes import ChangeComparison, ChangeKind, ObservationSnapshot, compare_observations
from .connectors.contracts import NormalizedReference, PageCoverage, PageResult
from .models import (
    AttributionConfidence,
    Observation,
    Provenance,
    Resource,
    ResourceChange,
    SearchCoverage,
    SearchRun,
    SearchRunQuery,
    SearchRunStatus,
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
    # Match analysis acceptance/reservation order: source before query/resource.
    source_id = SearchRunQuery.objects.values_list("search_run__company_source_id", flat=True).get(pk=query_id)
    CompanySource.objects.select_for_update().get(pk=source_id)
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
    record_page_scope(query, page)
    baseline_established = bool(page.references) and _has_prior_baseline(query.search_run)
    # Concurrent queries take any shared resource locks in the same order.
    for reference in sorted(page.references, key=_storage_key):
        query.reference_count += _persist_reference(
            query, reference, observed_at, reference in confirmed_references, baseline_established
        )

    if page.coverage != PageCoverage.FAILED:
        query.pages_processed += 1
    if page.coverage in (PageCoverage.PARTIAL, PageCoverage.COMPLETE, PageCoverage.EMPTY):
        query.position = page.next_position
    query.coverage = page.coverage.value
    if page.coverage == PageCoverage.EMPTY and query.reference_count:
        query.coverage = SearchCoverage.COMPLETE
    if query.coverage in (SearchCoverage.COMPLETE, SearchCoverage.EMPTY):
        record_absences(query, recorded_at=observed_at)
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
            "scope_fingerprint",
            "absence_comparison",
            "comparison_query",
        )
    )
    return True


def _storage_key(reference: NormalizedReference) -> tuple[str, str, str]:
    storage = reference.storage
    if storage is None or not all((storage.storage_type, storage.bucket, storage.path)):
        raise ValueError("A reference requires an exact storage identity.")
    return storage.storage_type, storage.bucket, storage.path


def _has_prior_baseline(run: SearchRun) -> bool:
    # Historical observations are usable even if their run only had partial coverage.
    # A completed empty inventory also establishes a baseline for this source.
    return SearchRun.objects.filter(company_source_id=run.company_source_id, pk__lt=run.pk).filter(
        Q(queries__observations__isnull=False)
        | Q(
            status=SearchRunStatus.COMPLETED,
            coverage__in=(SearchCoverage.COMPLETE, SearchCoverage.EMPTY),
        )
    ).exists()


def _persist_reference(
    query: SearchRunQuery,
    reference: NormalizedReference,
    observed_at: datetime,
    relationship_confirmed: bool,
    baseline_established: bool,
) -> bool:
    storage_type, bucket, path = _storage_key(reference)
    resource, resource_created = Resource.objects.select_for_update().get_or_create(
        company_source_id=query.search_run.company_source_id,
        storage_type=storage_type,
        bucket=bucket,
        path=path,
        defaults={"first_detected_at": observed_at, "last_observed_at": observed_at},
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
    if not resource_created and resource.last_observed_at < observed_at:
        resource.last_observed_at = observed_at
        resource.save(update_fields=["last_observed_at"])
    if created:
        _persist_change(query, resource, observation, reference, baseline_established)
    return created


def _persist_change(
    query: SearchRunQuery,
    resource: Resource,
    observation: Observation,
    reference: NormalizedReference,
    baseline_established: bool,
) -> None:
    # Every query in the run compares against the same earlier inventory.
    previous = (
        resource.observations.filter(search_run_query__search_run_id__lt=query.search_run_id)
        .select_related("provenance")
        .order_by("-observed_at", "-pk")
        .first()
    )
    current_snapshot = ObservationSnapshot(
        company_source_id=resource.company_source_id,
        observed_at=observation.observed_at,
        reference=reference,
    )
    previous_snapshot = None
    if previous is not None:
        provenance = getattr(previous, "provenance", None)
        previous_snapshot = ObservationSnapshot(
            company_source_id=resource.company_source_id,
            observed_at=previous.observed_at,
            reference=NormalizedReference(
                name=previous.name,
                storage=reference.storage,
                url=provenance.url if provenance else None,
                provider_id=provenance.provider_id if provenance else None,
                provider_bucket_id=provenance.provider_bucket_id if provenance else None,
                size_bytes=previous.size_bytes,
                published_at=previous.published_at,
                modified_at=previous.modified_at,
                captured_at=previous.captured_at,
                publisher=previous.publisher,
                attribution_evidence=tuple(previous.attribution_evidence),
            ),
        )
    comparison = compare_observations(
        previous_snapshot, current_snapshot, baseline_established=baseline_established
    )
    change, created = ResourceChange.objects.get_or_create(
        resource=resource,
        search_run_id=query.search_run_id,
        kind=comparison.kind.value,
        evidence_key=_change_evidence_key(comparison),
        defaults={
            "previous_observation": previous,
            "observation": observation,
            "differing_fields": list(comparison.differing_fields),
        },
    )
    if created and comparison.kind == ChangeKind.RELEVANT_CHANGE and (
        resource.last_relevant_change_at is None or resource.last_relevant_change_at < observation.observed_at
    ):
        resource.last_relevant_change_at = observation.observed_at
        resource.save(update_fields=["last_relevant_change_at"])
    if created:
        from analysis.incremental import record_inventory_change

        record_inventory_change(change)


def _change_evidence_key(comparison: ChangeComparison) -> str:
    fields = comparison.differing_fields
    if comparison.kind == ChangeKind.RELEVANT_CHANGE:
        # Provenance differences do not duplicate a change supported by the same measurements.
        fields = ("size_bytes", "modified_at")
    # Earlier evidence is common to the run. Only the differing current values identify
    # the variant, preserving exact strings and full timestamp precision.
    values = {field: getattr(comparison.current.reference, field) for field in fields}
    encoded = json.dumps(values, sort_keys=True, default=datetime.isoformat)
    return sha256(encoded.encode()).hexdigest()
