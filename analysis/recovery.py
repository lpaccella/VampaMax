"""State-aware recovery of abandoned analysis deliveries; never infer no-send."""

from datetime import timedelta

from asgiref.sync import async_to_sync, sync_to_async
from django.conf import settings
from django.db import connections, transaction
from django.db.models.functions import Now
from django.utils import timezone
from procrastinate.contrib.django import app
from procrastinate.contrib.django.django_connector import DjangoConnector
from procrastinate.contrib.django.models import ProcrastinateJob, ProcrastinateWorker
from procrastinate.jobs import Status
from procrastinate.manager import JobManager

from .dispatch import require_shared_database
from .models import AnalysisAttempt, LedgerAttempt


DELIVERY_TASK_NAME = "analysis.deliver_analysis"


@app.periodic(cron=f"* * * * * */{settings.JOB_RECOVERY_INTERVAL_SECONDS}")
@app.task(name="analysis.recover_deliveries", queue="maintenance",
          queueing_lock="analysis.recover_deliveries")
async def recover_deliveries(timestamp: int) -> None:
    require_shared_database()
    timeout = settings.WORKER_STALLED_SECONDS
    for job in await app.job_manager.get_stalled_jobs(seconds_since_heartbeat=timeout, queue="analysis"):
        if job.task_name == DELIVERY_TASK_NAME:
            await _recover_stalled(job.id, timeout)


@sync_to_async
def _recover_stalled(queue_id, timeout):
    using = settings.PROCRASTINATE_DATABASE_ALIAS
    snapshot = ProcrastinateJob.objects.using(using).filter(
        pk=queue_id, task_name=DELIVERY_TASK_NAME, queue_name="analysis", status="doing",
    ).first()
    if snapshot is None or not isinstance(snapshot.args, dict) or set(snapshot.args) != {"attempt_id"}:
        return
    attempt_id = snapshot.args["attempt_id"]
    if type(attempt_id) is not int or attempt_id < 1:
        return
    identity = AnalysisAttempt.objects.select_related("job__member", "job__incremental_version").filter(pk=attempt_id).first()
    if identity is None:
        return
    with transaction.atomic(using=using):
        # Exactly the session-lock namespace used by execute_attempt. A live
        # execution keeps it across evidence, reservation, transport and commit.
        with connections[using].cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))",
                           [f"analysis-resource:{identity.job.target.resource_id}"])
            if not cursor.fetchone()[0]:
                return
        job = ProcrastinateJob.objects.using(using).select_for_update(skip_locked=True).filter(
            pk=queue_id, task_name=DELIVERY_TASK_NAME, queue_name="analysis", status="doing",
        ).first()
        if job is None:
            return
        if job.worker_id is not None and not ProcrastinateWorker.objects.using(using).select_for_update(
            skip_locked=True,
        ).filter(pk=job.worker_id, last_heartbeat__lt=Now() - timedelta(seconds=timeout)).exists():
            return
        attempt = AnalysisAttempt.objects.select_for_update().get(pk=attempt_id)
        manager = JobManager(DjangoConnector(alias=using))
        terminal = Status.FAILED
        if attempt.queue_id == job.pk:
            committed = LedgerAttempt.objects.filter(work_id=attempt.job_id, attempt_number=attempt.number).exists()
            if attempt.status == AnalysisAttempt.Status.PENDING and not committed and not job.abort_requested:
                now = timezone.now()
                manager.retry_job_by_id(job_id=job.pk, retry_at=max(now, job.scheduled_at or now))
                return
            if attempt.status == AnalysisAttempt.Status.PENDING and committed:
                # Conservative repair of a legacy/inconsistent pending marker.
                # No release, new attempt, charge or assessment is fabricated.
                attempt.status = AnalysisAttempt.Status.UNCERTAIN
                attempt.delivered_at = attempt.delivered_at or timezone.now()
                attempt.save(update_fields=["status", "delivered_at"])
            if attempt.status in (AnalysisAttempt.Status.COMPLETED, AnalysisAttempt.Status.FAILED):
                terminal = Status.SUCCEEDED
            elif job.abort_requested and not committed:
                terminal = Status.ABORTED
        # Keep the original queue, worker, events and attempt for investigation.
        # UNCERTAIN remains outside automatic resumption, even after rollover.
        async_to_sync(manager.finish_job_by_id_async)(job_id=job.pk, status=terminal, delete_job=False)
