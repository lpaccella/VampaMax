"""Recover durable pending work; execution owns fresh terms and permission checks."""

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from procrastinate.contrib.django.models import ProcrastinateJob

from .budget import _resolve_wait
from .dispatch import require_shared_database
from .incremental import lock_job_source, select_latest_attempt
from .models import AnalysisAttempt, MonthlyBudget, PendingReservation
from .periods import open_period


# Same cadence and bounded dispatch pattern as the inventory monitor.
RESUME_TICK_INTERVAL_SECONDS = 60
RESUME_BATCH_SIZE = 50


def resume_pending(*, batch_size=RESUME_BATCH_SIZE):
    """Requeue pending attempts once after their previous delivery has ended.

    Queue insertion and the replacement queue identifier commit together. The
    increasing queue identifier rotates waits behind other pending work. A crash
    after a budget change is recovered by the next periodic tick. Neither an old
    estimate nor the pending reservation's amount authorizes new spending.
    """
    require_shared_database()
    if type(batch_size) is not int or batch_size < 1:
        raise ValueError("A positive dispatch batch size is required.")
    open_period(timezone.now())
    active = ProcrastinateJob.objects.filter(status__in=("todo", "doing")).values("pk")
    unresolved = PendingReservation.objects.filter(resolved_at__isnull=True).values("work_id")
    candidates = list(AnalysisAttempt.objects.filter(status="pending").filter(
        ~Q(job__incremental_version__pending_reason="superseded_uninspected")
        | Q(job_id__in=unresolved),
    ).exclude(
        queue_id__in=active,
    ).order_by("queue_id", "pk").values_list("pk", flat=True)[:batch_size])
    queued = []
    for attempt_id in candidates:
        with transaction.atomic():
            identity = AnalysisAttempt.objects.select_related("job__member", "job__incremental_version").get(pk=attempt_id)
            lock_job_source(identity.job, identity.job.target.resource.company_source.company_id)
            selected = select_latest_attempt(identity)
            attempt = AnalysisAttempt.objects.select_for_update().get(pk=selected.pk)
            if selected.pk != identity.pk:
                # Preserve superseded evidence/events, but its budget wait no
                # longer represents executable work. Use the ledger lock order.
                MonthlyBudget.objects.select_for_update().get(scope="installation")
                previous = PendingReservation.objects.filter(
                    work_id=identity.job_id, attempt_number=identity.number, resolved_at__isnull=True,
                ).first()
                if previous is not None and attempt.status == AnalysisAttempt.Status.PENDING:
                    # Transfer the pause identity before closing the old wait.
                    # These amounts are descriptive only; execution re-estimates.
                    PendingReservation.objects.get_or_create(
                        work_id=attempt.job_id, attempt_number=attempt.number,
                        defaults={"company_id": previous.company_id, "event_id": previous.event_id,
                                  "amounts_usd": previous.amounts_usd},
                    )
                _resolve_wait(identity.job_id, identity.number)
            if attempt.status != AnalysisAttempt.Status.PENDING:
                continue
            if ProcrastinateJob.objects.filter(pk=attempt.queue_id, status__in=("todo", "doing")).exists():
                continue
            from .tasks import deliver_analysis

            attempt.queue_id = deliver_analysis.defer(attempt_id=attempt.pk)
            attempt.save(update_fields=["queue_id"])
            queued.append(attempt.pk)
    return tuple(queued)
