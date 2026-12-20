"""Atomic application work and synchronous DjangoConnector queue insertion.

Only identifiers cross the queue. No evidence is acquired, no budget is reserved
and no provider or Telegram transport is reachable in this step.
"""

from uuid import UUID

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import DEFAULT_DB_ALIAS, transaction
from django.utils import timezone

from .batches import BatchConflict, _batch_and_source, _latest
from .models import (AnalysisAttempt, AnalysisJob, BatchDecision, IncrementalVersion,
                     LedgerAttempt, LedgerMovement, MovementKind)


def dispatch_incremental_version(*, version_id):
    """Queue identifier-only work once for an eligible indexed version."""
    from companies.models import CompanySource
    from .incremental import version_is_current

    require_shared_database()
    with transaction.atomic():
        source_id = IncrementalVersion.objects.values_list("resource__company_source_id", flat=True).get(pk=version_id)
        CompanySource.objects.select_for_update().get(pk=source_id)
        version = IncrementalVersion.objects.select_for_update().select_related("resource__company_source").get(pk=version_id)
        if not version_is_current(version):
            return None
        job, created = AnalysisJob.objects.get_or_create(incremental_version=version)
        if created:
            _enqueue(job, 1, job.pk)
        return job


def require_shared_database():
    # Batch and ledger services use the default ORM connection. A queue on another
    # alias could commit independently; fail before changing any acceptance.
    if settings.PROCRASTINATE_DATABASE_ALIAS != DEFAULT_DB_ALIAS:
        raise ImproperlyConfigured("Analysis and its queue require the same default database alias.")


def _enqueue(job, number, request_id):
    from .tasks import deliver_analysis

    attempt = AnalysisAttempt.objects.create(job=job, number=number, request_id=request_id)
    # defer is synchronous and shares this transaction, never transaction.on_commit.
    attempt.queue_id = deliver_analysis.defer(attempt_id=attempt.pk)
    attempt.save(update_fields=["queue_id"])
    return attempt


def _accepted(batch, source):
    if batch.invalidated_at is not None or _latest(source).pk != batch.pk or not BatchDecision.objects.filter(
        batch=batch, action=BatchDecision.Action.ACCEPTED,
    ).exists():
        raise BatchConflict("Dispatch requires a current accepted batch version.")


def dispatch_accepted_batch(*, batch_id, company_id):
    """Materialize eligible members once, including replay of an old acceptance.

    This is also safe inside decide_batch's outer transaction: acceptance, all
    individual jobs/attempts and every actual queue row commit or roll back together.
    """
    require_shared_database()
    with transaction.atomic():
        batch, source = _batch_and_source(batch_id, company_id)
        _accepted(batch, source)
        jobs = []
        for member in batch.members.filter(eligible=True):
            job, created = AnalysisJob.objects.get_or_create(member=member)
            if created:
                _enqueue(job, 1, batch.request_id)
            jobs.append(job)
        return tuple(jobs)


def reprocess_job(*, job_id, company_id, request_id):
    """Explicit idempotent request for another attempt of the same frozen work.

    No implicit retry, new evidence selection, new permissions or new spending
    approval is granted here. 6.15 must revalidate all execution prerequisites.
    Pending/uncertain attempts and unsettled reservations block a new request.
    """
    require_shared_database()
    request_id = UUID(str(request_id))
    with transaction.atomic():
        from django.db.models import Q
        from .incremental import lock_job_source, version_is_current

        identity = AnalysisJob.objects.filter(
            Q(member__batch__company_source__company_id=company_id)
            | Q(incremental_version__resource__company_source__company_id=company_id), pk=job_id,
        ).get()
        if identity.member_id is not None:
            batch, source = _batch_and_source(identity.member.batch_id, company_id)
            _accepted(batch, source)
        else:
            lock_job_source(identity, company_id)
            if not version_is_current(identity.incremental_version):
                raise BatchConflict("Reprocessing requires the current incremental version.")
        job = AnalysisJob.objects.select_for_update().get(pk=job_id)
        existing = job.attempts.filter(request_id=request_id).first()
        if existing is not None:
            return existing
        latest = job.attempts.order_by("-number").first()
        if latest is None or latest.status in (AnalysisAttempt.Status.PENDING, AnalysisAttempt.Status.UNCERTAIN):
            raise BatchConflict("An earlier analysis attempt is pending or requires reconciliation.")
        for ledger in LedgerAttempt.objects.filter(work_id=job.pk):
            movements = list(LedgerMovement.objects.filter(attempt=ledger))
            for reservation in movements:
                if reservation.kind == MovementKind.RESERVATION and not any(
                    entry.concept == reservation.concept
                    and entry.kind in (MovementKind.CHARGE, MovementKind.RELEASE)
                    for entry in movements
                ):
                    raise BatchConflict("An earlier reservation requires reconciliation.")
        return _enqueue(job, latest.number + 1, request_id)


def hold_delivery(*, attempt_id):
    """6.14 delivery checkpoint: remain pending, without self-requeue or spending.

    Procrastinate may finish this delivery; the durable application attempt stays
    pending for the execution service introduced in 6.15. Redelivery is a no-op.
    """
    require_shared_database()
    with transaction.atomic():
        attempt = AnalysisAttempt.objects.select_for_update().get(pk=attempt_id)
        if attempt.status == AnalysisAttempt.Status.PENDING and attempt.delivered_at is None:
            attempt.delivered_at = timezone.now()
            attempt.save(update_fields=["delivered_at"])
