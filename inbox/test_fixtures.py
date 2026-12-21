"""Fictional inbox history built from indexed pages, without executing jobs."""

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import transaction

from analysis.incremental import version_key
from analysis.models import (
    Assessment, AssessmentReview, BudgetPeriod, IncrementalVersion, MonthlyBudget, ReviewState,
)
from analysis.periods import open_period
from analysis.test_assessments import indexed_coverage, result
from companies.models import Company, CompanyQuery, Source
from content.models import ContentRequest
from inventory.absence import ScopedPageResult
from inventory.connectors.contracts import NormalizedReference, PageCoverage, PageRequest, StorageLocation
from inventory.models import Observation, SearchCoverage, SearchRunStatus
from inventory.persistence import persist_page


class ScenarioClock:
    """Start fifteen minutes before the winter Paris cutoff unless overridden."""

    def __init__(self, at=datetime(2026, 12, 20, 16, 45, tzinfo=UTC)):
        if at.utcoffset() is None:
            raise ValueError("An aware instant is required.")
        self._now = at.astimezone(UTC)

    def __call__(self):
        return self._now

    def advance(self, delta):
        self._now += delta
        return self._now


@dataclass(frozen=True)
class InboxScenario:
    clock: ScenarioClock
    bruma: Company
    orla: Company
    h17_v1: Assessment
    h17_v2: Assessment
    review: AssessmentReview
    h18: Assessment
    unchanged: Assessment
    unassessed: Observation
    pending_request: ContentRequest
    orla_h17: Assessment
    period: BudgetPeriod


def create_company_query(name, hostname):
    company = Company.objects.create(name=name, time_zone="Europe/Paris")
    company.domains.create(hostname=hostname)
    source = company.sources.create(source=Source.GRAYHATWARFARE, enabled=True)
    return source.queries.create(kind=CompanyQuery.Kind.LITERAL, original_text=name, enabled=True)


def make_reference(code, modified_at):
    path = f"{code}.pdf"
    return NormalizedReference(
        name=code, storage=StorageLocation(storage_type="aws", bucket="fictional", path=path),
        url=f"https://archive.example/{path}", provider_id=code, size_bytes=100,
        modified_at=modified_at, attribution_evidence=("Fictional index mention only.",),
    )


def record_page(query, references, at):
    """Keep normal provenance, changes and version keys, but never queue analysis."""
    source = query.company_source
    with patch("django.utils.timezone.now", return_value=at), patch("analysis.dispatch.dispatch_incremental_version"):
        run = source.search_runs.create(status=SearchRunStatus.RUNNING, started_at=at, request_count=1)
        snapshot = run.queries.create(
            company_query=query, kind=query.kind, original_text=query.original_text,
            effective_query=query.original_text, position=0,
        )
        page = ScopedPageResult(
            request=PageRequest(source_id=source.source, effective_query=snapshot.effective_query, position=0),
            coverage=PageCoverage.COMPLETE, references=tuple(references), scope_key="fictional-inbox",
        )
        if not persist_page(snapshot.pk, page, expected_pages_processed=0, observed_at=at):
            raise AssertionError("The fictional inventory page was not applied.")
    # The field default captured timezone.now at import. Date only versions
    # first observed on this page so a repeat preserves the original instant.
    IncrementalVersion.objects.filter(observation__search_run_query=snapshot).update(created_at=at)
    run.status = SearchRunStatus.COMPLETED
    run.coverage = SearchCoverage.COMPLETE
    run.finished_at = at
    run.save(update_fields=["status", "coverage", "finished_at"])
    return {item.name: item for item in snapshot.observations.select_related("resource", "provenance")}


def create_assessment(observation, *, priority, at, confidence="low"):
    version = version_key(observation)
    assessment = Assessment.objects.create(
        resource=observation.resource, observation=observation, provenance=observation.provenance,
        evidence_version=version, model="fictional-inbox", prompt_version="prompt-1",
        input_policy_version="input-policy-1", assessed_at=at, coverage=indexed_coverage(),
        result=result(priority=priority, confidence=confidence),
    )
    observation.resource.analysis_versions.filter(evidence_version=version).update(pending_reason="")
    return assessment


@transaction.atomic
def create_inbox_scenario(*, clock=None):
    """Seed one test installation. The current Bruma cycle has two assessed changes."""
    clock = clock if clock is not None else ScenarioClock()
    now = clock()
    baseline = now - timedelta(days=1)
    current = now - timedelta(minutes=5)
    bruma = create_company_query("Bruma Nácar", "bruma.example")
    orla = create_company_query("Orla Junco", "orla.example")
    owner = get_user_model().objects.create_user(username="fictional-owner", date_joined=baseline)
    MonthlyBudget.objects.create(limit_usd=Decimal("10"))
    period = open_period(now)

    original = make_reference("H-17", baseline - timedelta(days=2))
    stable = make_reference("H-16", baseline - timedelta(days=3))
    first = record_page(bruma, [original, stable], baseline)
    h17_v1 = create_assessment(first["H-17"], priority="medium", at=baseline + timedelta(minutes=1))
    review = AssessmentReview.objects.create(
        assessment=h17_v1, reviewer=owner, state=ReviewState.IN_REVIEW,
        reason="Check the original publication context.", reviewed_at=baseline + timedelta(minutes=3),
    )
    unchanged = create_assessment(first["H-16"], priority="low", at=baseline + timedelta(minutes=2))

    revised = replace(original, size_bytes=220, modified_at=current - timedelta(hours=1))
    latest = record_page(bruma, [
        stable, revised, make_reference("H-18", current), make_reference("H-19", current),
    ], current)
    h17_v2 = create_assessment(latest["H-17"], priority="high", at=current + timedelta(minutes=1))
    h18 = create_assessment(latest["H-18"], priority="medium", confidence="high", at=now)
    unassessed = latest["H-19"]
    pending = ContentRequest.objects.create(
        company=bruma.company_source.company, resource=unassessed.resource,
        provenance=unassessed.provenance, requested_at=current + timedelta(minutes=2),
        reason="Approve access to the fictional third-party reference.",
    )

    # Identical storage location, provider ID and URL, independent company context.
    other = record_page(orla, [revised], current)
    orla_h17 = create_assessment(other["H-17"], priority="low", at=current + timedelta(minutes=1))
    return InboxScenario(
        clock=clock, bruma=bruma.company_source.company, orla=orla.company_source.company,
        h17_v1=h17_v1, h17_v2=h17_v2, review=review, h18=h18, unchanged=unchanged,
        unassessed=unassessed, pending_request=pending, orla_h17=orla_h17, period=period,
    )
