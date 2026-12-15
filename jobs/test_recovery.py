from datetime import timedelta
from unittest.mock import patch

from asgiref.sync import async_to_sync
from django.conf import settings
from django.db import connection
from django.test import TransactionTestCase
from procrastinate.contrib.django import app
from procrastinate.contrib.django.models import ProcrastinateJob

from companies.models import Company

from .recovery import recover_local_jobs
from .services import enqueue_local_job
from .tasks import LOCAL_RESULT, record_local_result


class RecoveryTests(TransactionTestCase):
    def setUp(self):
        self.company = Company.objects.create(name="Duna Azur")

    def enqueue_job(self):
        job = enqueue_local_job(company_id=self.company.pk)
        queued = ProcrastinateJob.objects.get(
            task_name=record_local_result.name, args={"job_id": job.pk}
        )
        self.addCleanup(self.delete_queue_job, queued.pk)
        return job, queued.pk

    def delete_queue_job(self, queue_id):
        # Django's test flush skips the unmanaged Procrastinate model.
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM procrastinate_jobs WHERE id = %s", [queue_id])

    def claim_job(self, queue_id, *, queue="default"):
        manager = app.job_manager
        worker_id = async_to_sync(manager.register_worker)()
        self.addCleanup(async_to_sync(manager.unregister_worker), worker_id)
        queued = async_to_sync(manager.fetch_job)(queues=[queue], worker_id=worker_id)
        self.assertIsNotNone(queued)
        self.assertEqual(queued.id, queue_id)
        return worker_id

    def expire_heartbeat(self, worker_id):
        age = timedelta(seconds=settings.WORKER_STALLED_SECONDS + 60)
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE procrastinate_workers SET last_heartbeat = NOW() - %s WHERE id = %s",
                [age, worker_id],
            )

    def run_recovery(self):
        async_to_sync(recover_local_jobs.func)(timestamp=0)

    def test_expired_heartbeat_requeues_the_same_job_once(self):
        job, queue_id = self.enqueue_job()
        worker_id = self.claim_job(queue_id)
        self.expire_heartbeat(worker_id)

        self.run_recovery()
        self.run_recovery()

        queued = ProcrastinateJob.objects.get(pk=queue_id)
        self.assertEqual((queued.status, queued.attempts), ("todo", 1))
        self.assertEqual(queued.args, {"job_id": job.pk})
        self.claim_job(queue_id)
        record_local_result(**queued.args)
        job.refresh_from_db()
        self.assertEqual(job.result, LOCAL_RESULT)

    def test_live_worker_is_left_alone_even_when_the_job_started_long_ago(self):
        _, queue_id = self.enqueue_job()
        worker_id = self.claim_job(queue_id)
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE procrastinate_events SET at = NOW() - INTERVAL '1 day' "
                "WHERE job_id = %s AND type = 'started'",
                [queue_id],
            )

        self.run_recovery()

        queued = ProcrastinateJob.objects.get(pk=queue_id)
        self.assertEqual(
            (queued.status, queued.attempts, queued.worker_id), ("doing", 0, worker_id)
        )

    def test_heartbeat_refreshed_after_detection_prevents_retry(self):
        _, queue_id = self.enqueue_job()
        worker_id = self.claim_job(queue_id)
        self.expire_heartbeat(worker_id)
        manager = app.job_manager
        get_stalled_jobs = manager.get_stalled_jobs

        async def refresh_after_detection(**kwargs):
            stalled = await get_stalled_jobs(**kwargs)
            self.assertEqual([job.id for job in stalled], [queue_id])
            await manager.update_heartbeat(worker_id)
            return stalled

        with patch.object(manager, "get_stalled_jobs", side_effect=refresh_after_detection):
            self.run_recovery()

        queued = ProcrastinateJob.objects.get(pk=queue_id)
        self.assertEqual(
            (queued.status, queued.attempts, queued.worker_id), ("doing", 0, worker_id)
        )

    def test_recovers_a_job_after_worker_startup_prunes_the_heartbeat(self):
        _, queue_id = self.enqueue_job()
        worker_id = self.claim_job(queue_id)
        self.expire_heartbeat(worker_id)
        pruned = async_to_sync(app.job_manager.prune_stalled_workers)(settings.WORKER_STALLED_SECONDS)
        self.assertIn(worker_id, pruned)
        self.assertIsNone(ProcrastinateJob.objects.get(pk=queue_id).worker_id)

        self.run_recovery()

        queued = ProcrastinateJob.objects.get(pk=queue_id)
        self.assertEqual((queued.status, queued.attempts), ("todo", 1))

    def test_unrelated_task_with_an_expired_heartbeat_is_not_retried(self):
        queue_id = app.configure_task(
            name="jobs.other_test_task", allow_unknown=True, queue="other"
        ).defer()
        self.addCleanup(self.delete_queue_job, queue_id)
        worker_id = self.claim_job(queue_id, queue="other")
        self.expire_heartbeat(worker_id)

        self.run_recovery()

        queued = ProcrastinateJob.objects.get(pk=queue_id)
        self.assertEqual(
            (queued.status, queued.attempts, queued.worker_id), ("doing", 0, worker_id)
        )

    def test_reexecution_keeps_a_result_committed_before_interruption(self):
        job, queue_id = self.enqueue_job()
        worker_id = self.claim_job(queue_id)
        record_local_result(job_id=job.pk)
        result_before = self.result_row(job.pk)
        self.assertEqual(result_before[0], LOCAL_RESULT)
        self.expire_heartbeat(worker_id)

        self.run_recovery()
        self.claim_job(queue_id)
        queued = ProcrastinateJob.objects.get(pk=queue_id)
        record_local_result(**queued.args)

        self.assertEqual(self.result_row(job.pk), result_before)

    def result_row(self, job_id):
        # xmin identifies the row version and changes even on an identical UPDATE.
        with connection.cursor() as cursor:
            cursor.execute("SELECT result, xmin::text FROM jobs_job WHERE id = %s", [job_id])
            return cursor.fetchone()
