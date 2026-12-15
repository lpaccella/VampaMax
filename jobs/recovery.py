from datetime import timedelta

from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import transaction
from django.db.models.functions import Now
from django.utils import timezone
from procrastinate.contrib.django import app
from procrastinate.contrib.django.django_connector import DjangoConnector
from procrastinate.contrib.django.models import ProcrastinateJob, ProcrastinateWorker
from procrastinate.manager import JobManager

from inventory.tasks import run_search_page

from .tasks import record_local_result


_RECOVERABLE_TASK_NAMES = (record_local_result.name, run_search_page.name)


# The periodic deferrer checks the latest tick on startup and runs subsequent ticks.
@app.periodic(cron=f"* * * * * */{settings.JOB_RECOVERY_INTERVAL_SECONDS}")
@app.task(
    name="jobs.recover_local_jobs",
    queue="maintenance",
    priority=10,
    queueing_lock="jobs.recover_local_jobs",
)
async def recover_local_jobs(timestamp: int) -> None:
    timeout = settings.WORKER_STALLED_SECONDS
    stalled_jobs = await app.job_manager.get_stalled_jobs(seconds_since_heartbeat=timeout)
    for job in stalled_jobs:
        if job.task_name in _RECOVERABLE_TASK_NAMES:
            await _retry_if_still_stalled(job.id, timeout)


@sync_to_async
def _retry_if_still_stalled(queue_id: int, timeout: int) -> None:
    using = settings.PROCRASTINATE_DATABASE_ALIAS
    with transaction.atomic(using=using):
        job = (
            ProcrastinateJob.objects.using(using)
            .select_for_update(skip_locked=True)
            .filter(pk=queue_id, task_name__in=_RECOVERABLE_TASK_NAMES, status="doing")
            .first()
        )
        if job is None:
            return

        if job.worker_id is not None:
            # Lock the expired heartbeat until the retry commits. A worker being
            # updated or pruned can be checked on the next pass.
            worker_expired = (
                ProcrastinateWorker.objects.using(using)
                .select_for_update(skip_locked=True)
                .filter(
                    pk=job.worker_id,
                    last_heartbeat__lt=Now() - timedelta(seconds=timeout),
                )
                .exists()
            )
            if not worker_expired:
                return

        # Use the native retry on the Django connection holding both row locks.
        manager = JobManager(DjangoConnector(alias=using))
        now = timezone.now()
        manager.retry_job_by_id(job_id=job.pk, retry_at=max(now, job.scheduled_at or now))
