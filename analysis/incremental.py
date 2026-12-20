"""Transactional inventory triggers and latest-version selection, without I/O.

Only size plus modification time establish a relevant indexed change (A06).
Polling dates, prose and provider identifiers never enter the version key.
The inventory source lock serializes event insertion, dispatch and reservation.
Permission, fresh per-version estimates and spending remain execution concerns.
"""

from hashlib import sha256
import json

from django.db import transaction
from django.db.models import Q

from companies.models import CompanySource
from inventory.changes import ChangeKind
from inventory.models import SearchCoverage, SearchRun, SearchRunStatus

from .models import AnalysisAttempt, Assessment, IncrementalVersion
from .pricing import utc_instant


def version_key(observation):
    values = [observation.resource_id, observation.size_bytes,
              utc_instant(observation.modified_at).isoformat() if observation.modified_at else None]
    return sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()


def latest_version(resource_id):
    # Run order is the inventory comparison order; observations break ties
    # between distinct variants discovered during the same run.
    return IncrementalVersion.objects.filter(resource_id=resource_id, changes__isnull=False).order_by(
        "-changes__search_run_id", "-changes__observation__observed_at", "-changes__observation_id",
    ).first()


def completed_baseline_before(change):
    return SearchRun.objects.filter(
        company_source_id=change.resource.company_source_id, pk__lt=change.search_run_id,
        status=SearchRunStatus.COMPLETED, coverage__in=(SearchCoverage.COMPLETE, SearchCoverage.EMPTY),
    ).exists()


def lock_job_source(job, company_id):
    return CompanySource.objects.select_for_update().get(
        pk=job.target.resource.company_source_id, company_id=company_id,
    )


def version_is_current(version):
    latest = latest_version(version.resource_id)
    return (version.incremental and version.resource.company_source.enabled
            and latest is not None and latest.pk == version.pk)


def record_inventory_change(change):
    """Called in persist_page's source-locked transaction, before its checkpoint.

    A fresh source's entire baseline remains initial-batch work, even across
    partial runs. It cannot inherit another source's acceptance. Existing
    observations, events, assessments and reviews are never rewritten.
    """
    from .dispatch import dispatch_incremental_version

    if change.kind not in (ChangeKind.BASELINE, ChangeKind.NEW, ChangeKind.RELEVANT_CHANGE):
        return None
    eligible = change.kind != ChangeKind.BASELINE and completed_baseline_before(change)
    version, _ = IncrementalVersion.objects.get_or_create(
        resource_id=change.resource_id, evidence_version=version_key(change.observation),
        defaults={"observation_id": change.observation_id, "incremental": eligible,
                  "pending_reason": "awaiting_execution" if eligible else "initial_batch_required"},
    )
    version.changes.add(change)
    latest = latest_version(change.resource_id)
    for older in IncrementalVersion.objects.filter(resource_id=change.resource_id).exclude(pk=latest.pk):
        if (not Assessment.objects.filter(
                Q(observation_id=older.observation_id)
                | Q(resource_id=older.resource_id, evidence_version=older.evidence_version),
            ).exists()
                and not AnalysisAttempt.objects.filter(job__incremental_version=older).exclude(status="pending").exists()):
            IncrementalVersion.objects.filter(pk=older.pk).update(pending_reason="superseded_uninspected")
    if version.pk == latest.pk and version.incremental:
        if version.pending_reason == "superseded_uninspected":
            IncrementalVersion.objects.filter(pk=version.pk).update(pending_reason="awaiting_execution")
        dispatch_incremental_version(version_id=version.pk)
    return version


@transaction.atomic
def select_latest_attempt(attempt):
    """Resume automatic pending work against the latest relevant version only.

    This routes delivery to the version's existing attempt, without requeueing,
    changing frozen initial membership or implicitly retrying failed sends.
    """
    from .dispatch import dispatch_incremental_version

    job = attempt.job
    lock_job_source(job, job.target.resource.company_source.company_id)
    attempt.refresh_from_db()
    if attempt.status != AnalysisAttempt.Status.PENDING or attempt.number != 1:
        return attempt
    latest = latest_version(job.target.resource_id)
    if latest is None or not latest.incremental:
        return attempt
    current = dispatch_incremental_version(version_id=latest.pk)
    return current.attempts.order_by("-number").first() if current is not None else attempt
