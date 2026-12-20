from datetime import timedelta
from unittest.mock import Mock, patch

from asgiref.sync import async_to_sync
from django.conf import settings
from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from procrastinate.contrib.django import app
from procrastinate.contrib.django.models import ProcrastinateJob, ProcrastinateWorker
from procrastinate.jobs import Status

from jobs.testing import clean_created_queue_rows_after_test

from companies.models import Company, CompanyQuery, Source
from jobs.recovery import recover_local_jobs

from .connectors.contracts import (
    NormalizedReference,
    PageCoverage,
    PageReason,
    PageReasonCode,
    PageResult,
    StorageLocation,
)
from .models import Observation, Resource, SearchRunStatus
from .runner import next_pending_query
from .services import _enqueue_pending_page, start_search
from .tasks import run_search_page


class InventoryRecoveryTests(TransactionTestCase):
    reference = NormalizedReference(
        name="Fixture.txt",
        storage=StorageLocation(storage_type="aws", bucket="fixture-bucket", path="Fixture.txt"),
    )

    def setUp(self):
        clean_created_queue_rows_after_test(self)
        self.addCleanup(self.delete_queue_jobs)
        company = Company.objects.create(name="Estela Nácar")
        source = company.sources.create(source=Source.GRAYHATWARFARE, enabled=True)
        source.queries.create(
            kind=CompanyQuery.Kind.LITERAL, original_text="Fixture.txt", enabled=True
        )
        self.run = start_search(source.pk)
        self.first = self.queued_jobs().get()

        self.worker_id = self.register_worker()
        self.claimed = self.fetch_job(self.worker_id)
        self.assertIsNotNone(self.claimed)
        self.assertEqual(self.claimed.id, self.first.pk)

    @staticmethod
    def delete_queue_jobs():
        # Django's flush skips the unmanaged Procrastinate table.
        with connection.cursor() as cursor:
            cursor.execute(
                "DELETE FROM procrastinate_jobs WHERE task_name = %s", [run_search_page.name]
            )

    @staticmethod
    def queued_jobs():
        return ProcrastinateJob.objects.filter(task_name=run_search_page.name).order_by("pk")

    def register_worker(self):
        manager = app.job_manager
        worker_id = async_to_sync(manager.register_worker)()
        self.addCleanup(async_to_sync(manager.unregister_worker), worker_id)
        return worker_id

    @staticmethod
    def fetch_job(worker_id):
        return async_to_sync(app.job_manager.fetch_job)(
            queues=[run_search_page.queue], worker_id=worker_id
        )

    def expire_heartbeat(self):
        age = timedelta(seconds=settings.WORKER_STALLED_SECONDS + 60)
        ProcrastinateWorker.objects.filter(pk=self.worker_id).update(last_heartbeat=timezone.now() - age)

    @staticmethod
    def recover():
        async_to_sync(recover_local_jobs.func)(timestamp=0)

    def fake_page(self, request):
        if request.position == 0:
            return PageResult(
                request=request, coverage=PageCoverage.PARTIAL,
                references=(self.reference,), next_position=4,
            )
        self.assertEqual(request.position, 4)
        return PageResult(request=request, coverage=PageCoverage.EMPTY)

    @override_settings(INVENTORY_REAL_ENABLED=False)
    def execute_first_page(self):
        with override_settings(INVENTORY_PAGE_READER=self.fake_page):
            run_search_page(**self.first.args)

    @override_settings(INVENTORY_REAL_ENABLED=False)
    def drain_queue(self):
        worker_id = self.register_worker()
        finish = async_to_sync(app.job_manager.finish_job)
        reader = Mock(side_effect=self.fake_page)
        with override_settings(INVENTORY_PAGE_READER=reader):
            for _ in range(3):
                job = self.fetch_job(worker_id)
                if job is None:
                    return [call.args[0].position for call in reader.call_args_list]
                queued = self.queued_jobs().get(pk=job.id)
                run_search_page(**queued.args)
                finish(job, Status.SUCCEEDED, delete_job=False)
        self.fail("The inventory queue did not drain after the expected deliveries.")

    @staticmethod
    def resource_versions():
        with connection.cursor() as cursor:
            cursor.execute("SELECT id, xmin::text FROM inventory_resource ORDER BY id")
            return cursor.fetchall()

    def test_live_worker_keeps_an_old_inventory_delivery_active(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE procrastinate_events SET at = NOW() - INTERVAL '1 day' "
                "WHERE job_id = %s AND type = 'started'",
                [self.first.pk],
            )

        self.recover()

        self.first.refresh_from_db()
        self.assertEqual((self.first.status, self.first.attempts, self.first.worker_id), (
            "doing", 0, self.worker_id,
        ))

    def test_expired_worker_replays_the_page_that_rolled_back_before_commit(self):
        def enqueue_then_interrupt(run, *, using):
            _enqueue_pending_page(run, using=using)
            self.assertEqual(self.queued_jobs().count(), 2)
            self.assertEqual(Observation.objects.count(), 1)
            raise RuntimeError("Fixture interruption before commit")

        with patch("inventory.services._enqueue_pending_page", side_effect=enqueue_then_interrupt):
            with self.assertRaisesRegex(RuntimeError, "Fixture interruption before commit"):
                self.execute_first_page()

        self.run.refresh_from_db()
        self.assertEqual(self.run.request_count, 0)
        self.assertEqual(next_pending_query(self.run).position, 0)
        self.assertFalse(Resource.objects.exists())
        self.assertEqual(self.queued_jobs().count(), 1)

        self.expire_heartbeat()
        self.recover()
        self.recover()

        requeued = self.queued_jobs().get()
        self.assertEqual((requeued.pk, requeued.args), (self.first.pk, self.first.args))
        self.assertEqual((requeued.status, requeued.attempts), ("todo", 1))
        self.assertEqual(self.drain_queue(), [0, 4])
        self.assertEqual(list(self.queued_jobs().values_list("status", flat=True)), [
            "succeeded", "succeeded",
        ])
        self.run.refresh_from_db()
        self.assertEqual((self.run.status, self.run.request_count), (SearchRunStatus.COMPLETED, 2))
        self.assertEqual(Observation.objects.count(), 1)

    def test_after_page_commit_redelivery_only_reads_the_pending_continuation(self):
        self.execute_first_page()
        continuation = self.queued_jobs().last()
        self.assertEqual(continuation.args["expected_position"], 4)
        self.assertEqual(next_pending_query(self.run).position, 4)
        self.first.refresh_from_db()
        self.assertEqual(self.first.status, "doing")
        before = self.resource_versions()

        self.expire_heartbeat()
        self.recover()

        self.first.refresh_from_db()
        self.assertEqual((self.first.status, self.first.attempts), ("todo", 1))
        self.assertEqual(self.drain_queue(), [4])
        self.assertEqual(list(self.queued_jobs().values_list("pk", "status")), [
            (self.first.pk, "succeeded"), (continuation.pk, "succeeded"),
        ])
        self.assertEqual(self.resource_versions(), before)
        self.assertEqual(Observation.objects.count(), 1)
        self.run.refresh_from_db()
        self.assertEqual((self.run.status, self.run.request_count), (SearchRunStatus.COMPLETED, 2))

    def test_completion_after_detection_prevents_recovery(self):
        self.execute_first_page()
        self.expire_heartbeat()
        manager = app.job_manager
        get_stalled_jobs = manager.get_stalled_jobs

        async def finish_after_detection(**kwargs):
            stalled = await get_stalled_jobs(**kwargs)
            self.assertEqual([job.id for job in stalled], [self.first.pk])
            await manager.finish_job(self.claimed, Status.SUCCEEDED, delete_job=False)
            return stalled

        with patch.object(manager, "get_stalled_jobs", side_effect=finish_after_detection):
            self.recover()

        self.first.refresh_from_db()
        self.assertEqual(self.first.status, "succeeded")
        self.assertEqual(self.queued_jobs().count(), 2)
        self.assertEqual(self.queued_jobs().last().status, "todo")
        self.assertEqual(Observation.objects.count(), 1)

    def test_recovering_a_stale_delivery_does_not_pull_forward_a_scheduled_retry(self):
        def rate_limited(request):
            return PageResult(
                request=request, coverage=PageCoverage.FAILED,
                reason=PageReason(
                    code=PageReasonCode.RATE_LIMITED, detail="Fixture limit.", retry_after_seconds=3600,
                ),
            )

        with override_settings(INVENTORY_PAGE_READER=rate_limited, INVENTORY_REAL_ENABLED=False):
            run_search_page(**self.first.args)
        retry = self.queued_jobs().last()
        scheduled_at = retry.scheduled_at
        self.assertEqual(scheduled_at, next_pending_query(self.run).next_retry_at)

        self.expire_heartbeat()
        self.recover()

        self.assertEqual(self.drain_queue(), [])
        retry.refresh_from_db()
        self.assertEqual((retry.status, retry.attempts, retry.scheduled_at), ("todo", 0, scheduled_at))
        self.assertEqual(self.queued_jobs().count(), 2)
        self.run.refresh_from_db()
        self.assertEqual((self.run.status, self.run.request_count), (SearchRunStatus.WAITING_RETRY, 1))

    def test_recovering_a_claimed_job_respects_its_future_schedule(self):
        # Model a job claimed before the clock moved backwards.
        scheduled_at = timezone.now() + timedelta(hours=1)
        self.queued_jobs().filter(pk=self.first.pk).update(scheduled_at=scheduled_at)
        self.expire_heartbeat()

        self.recover()

        self.first.refresh_from_db()
        self.assertEqual((self.first.status, self.first.scheduled_at), ("todo", scheduled_at))
        self.assertEqual(self.drain_queue(), [])
