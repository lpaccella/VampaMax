"""Recover abandoned content deliveries from the periodic maintenance queue."""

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

from . import processing
from .models import ContentRequest, DownloadAttempt
from .services import finish_cancelled
from .temporary import processor_has_artifacts


DELIVERY_TASK_NAME = "content.deliver_content"


def attempt_lock_key(attempt_id):
    return f"content.attempt:{attempt_id}"


# Procrastinate's periodic deferrer checks at startup and at subsequent ticks.
@app.periodic(cron=f"* * * * * */{settings.JOB_RECOVERY_INTERVAL_SECONDS}")
@app.task(name="content.recover_deliveries", queue="maintenance", queueing_lock="content.recover_deliveries")
async def recover_deliveries(timestamp: int) -> None:
    timeout = settings.WORKER_STALLED_SECONDS
    for job in await app.job_manager.get_stalled_jobs(seconds_since_heartbeat=timeout, queue="content"):
        if job.task_name == DELIVERY_TASK_NAME:
            await _retry_stalled(job.id, timeout)


@sync_to_async
def _retry_stalled(queue_id: int, timeout: int) -> None:
    using = settings.PROCRASTINATE_DATABASE_ALIAS
    snapshot = ProcrastinateJob.objects.using(using).filter(
        pk=queue_id, task_name=DELIVERY_TASK_NAME, queue_name="content", status="doing",
    ).first()
    if snapshot is None:
        return
    attempt_id = snapshot.args.get("attempt_id") if isinstance(snapshot.args, dict) else None
    if type(attempt_id) is not int or attempt_id < 1 or snapshot.queueing_lock != attempt_lock_key(attempt_id):
        return
    with transaction.atomic(using=using):
        # A stale heartbeat alone cannot release a live delivery. The worker's
        # session lock and its receiver's lease cover the two independent processes.
        with connections[using].cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))", [attempt_lock_key(attempt_id)])
            if not cursor.fetchone()[0]:
                return
        if processor_has_artifacts(attempt_id, processing.SOCKETS):
            return
        abandoned = None
        if snapshot.abort_requested:
            attempt = DownloadAttempt.objects.using(using).filter(pk=attempt_id).first()
            if attempt is not None:
                if not ContentRequest.objects.using(using).select_for_update(skip_locked=True).filter(
                    pk=attempt.request_id,
                ).exists():
                    return
                attempt.refresh_from_db()
                abandoned = attempt
        job = ProcrastinateJob.objects.using(using).select_for_update(skip_locked=True).filter(
            pk=queue_id, task_name=DELIVERY_TASK_NAME, queue_name="content", status="doing",
        ).first()
        if job is None:
            return
        if job.worker_id is not None and not ProcrastinateWorker.objects.using(using).select_for_update(
            skip_locked=True,
        ).filter(pk=job.worker_id, last_heartbeat__lt=Now() - timedelta(seconds=timeout)).exists():
            return
        manager = JobManager(DjangoConnector(alias=using))
        if job.abort_requested:
            if not snapshot.abort_requested:
                return  # The cancellation raced this check. Try again on the next tick.
            if abandoned is not None:
                finish_cancelled(abandoned)
            async_to_sync(manager.finish_job_by_id_async)(job_id=job.pk, status=Status.ABORTED, delete_job=False)
            return
        if ProcrastinateJob.objects.using(using).filter(
            task_name=DELIVERY_TASK_NAME, queue_name="content", queueing_lock=job.queueing_lock, status="todo",
        ).exists():
            # A newer delivery is already queued. Release this stale row's
            # execution lock using the queue's terminal transition.
            async_to_sync(manager.finish_job_by_id_async)(job_id=job.pk, status=Status.FAILED, delete_job=False)
            return
        now = timezone.now()
        manager.retry_job_by_id(job_id=job.pk, retry_at=max(now, job.scheduled_at or now))
