"""PostgreSQL recovery decisions and fictional end-to-end execution."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event
from unittest.mock import patch

from asgiref.sync import async_to_sync
from django.conf import settings
from django.db import connection, connections
from django.test import SimpleTestCase, TransactionTestCase
from procrastinate.contrib.django import app
from procrastinate.contrib.django.models import ProcrastinateEvent, ProcrastinateJob, ProcrastinateWorker
from procrastinate.periodic import PeriodicDeferrer

from analysis import test_incremental as fixture
from analysis.models import AnalysisAttempt, Assessment, LedgerAttempt, LedgerMovement
from analysis.recovery import DELIVERY_TASK_NAME, recover_deliveries
from analysis.resume import resume_pending
from analysis.workflow import execute_attempt
from jobs.recovery import recover_local_jobs


class RecoveryRegistrationTests(SimpleTestCase):
    def test_analysis_recovery_is_registered_on_maintenance(self):
        task = app.tasks["analysis.recover_deliveries"]
        self.assertEqual(task.queue, "maintenance")
        self.assertEqual(task.queueing_lock, "analysis.recover_deliveries")
        deferrer = PeriodicDeferrer(app.periodic_registry)
        self.assertTrue(any(periodic.task.name == task.name
                            for periodic, _ in deferrer.get_previous_tasks(at=1800000000)))


class RecoveryTests(TransactionTestCase):
    for _name in ("setUp", "clean_queue", "configured_query", "reference", "changed", "start_query",
                  "page", "observe", "resource", "price", "context", "respond", "attempt"):
        locals()[_name] = getattr(fixture.IncrementalTests, _name)
    del _name

    def claim(self, *, stale=True):
        worker = async_to_sync(app.job_manager.register_worker)()
        self.addCleanup(async_to_sync(app.job_manager.unregister_worker), worker)
        job = async_to_sync(app.job_manager.fetch_job)(queues=["analysis"], worker_id=worker)
        self.assertIsNotNone(job)
        self.assertEqual(job.task_name, DELIVERY_TASK_NAME)
        if stale:
            ProcrastinateWorker.objects.filter(pk=worker).update(
                last_heartbeat=fixture.timezone.now() - timedelta(seconds=settings.WORKER_STALLED_SECONDS + 60))
        return job, worker

    def prepare(self):
        self.observe(self.changed())
        return self.attempt()

    def recover(self):
        async_to_sync(recover_deliveries.func)(timestamp=0)

    def test_before_reservation_retries_same_delivery_and_spends_once(self):
        attempt = self.prepare()
        job, _ = self.claim()
        self.recover()
        self.recover()
        queued = ProcrastinateJob.objects.get(pk=job.id)
        self.assertEqual((queued.status, queued.attempts), ("todo", 1))
        self.assertEqual(queued.args, {"attempt_id": attempt.pk})
        self.claim(stale=False)
        self.assertEqual(execute_attempt(attempt_id=attempt.pk).status, "completed")
        self.assertEqual(execute_attempt(attempt_id=attempt.pk).status, "completed")
        self.assertEqual((len(self.calls), LedgerAttempt.objects.count(), Assessment.objects.count()), (1, 1, 1))
        self.assertEqual(LedgerMovement.objects.filter(kind="charge", concept="ai").count(), 1)

    def test_uncertain_delivery_keeps_reservation_and_never_resends(self):
        attempt = self.prepare()
        job, _ = self.claim()
        self.unknown_usage = True
        self.assertEqual(execute_attempt(attempt_id=attempt.pk).status, "uncertain")
        movements = list(LedgerMovement.objects.values_list("pk", "kind", "amount_usd"))
        assessments = list(Assessment.objects.values_list("pk", "assessed_at"))
        self.recover()
        self.recover()
        self.assertEqual(resume_pending(), ())
        queued = ProcrastinateJob.objects.get(pk=job.id)
        self.assertEqual(queued.status, "failed")
        self.assertFalse(ProcrastinateEvent.objects.filter(job_id=job.id, type="deferred_for_retry").exists())
        self.assertEqual(execute_attempt(attempt_id=attempt.pk).status, "uncertain")
        self.assertEqual(list(LedgerMovement.objects.values_list("pk", "kind", "amount_usd")), movements)
        self.assertTrue(all(kind == "reservation" for _, kind, _ in movements))
        self.assertEqual(len(self.calls), 1)
        # A valid redacted response can exist while its billing remains unknown.
        self.assertEqual(list(Assessment.objects.values_list("pk", "assessed_at")), assessments)

    def test_reconciled_delivery_remains_closed_without_new_movements_or_assessment(self):
        attempt = self.prepare()
        job, _ = self.claim()
        execute_attempt(attempt_id=attempt.pk)
        before = (list(LedgerMovement.objects.values_list("pk", "kind", "amount_usd")),
                  list(Assessment.objects.values_list("pk", "assessed_at")))
        self.recover()
        self.recover()
        self.assertEqual(resume_pending(), ())
        self.assertEqual(ProcrastinateJob.objects.get(pk=job.id).status, "succeeded")
        self.assertEqual((list(LedgerMovement.objects.values_list("pk", "kind", "amount_usd")),
                          list(Assessment.objects.values_list("pk", "assessed_at"))), before)
        self.assertEqual(len(self.calls), 1)

    def test_recent_or_refreshed_heartbeat_prevents_recovery(self):
        self.prepare()
        job, worker = self.claim(stale=False)
        self.recover()
        self.assertEqual(ProcrastinateJob.objects.get(pk=job.id).status, "doing")
        manager = app.job_manager
        original = manager.get_stalled_jobs
        ProcrastinateWorker.objects.filter(pk=worker).update(
            last_heartbeat=fixture.timezone.now() - timedelta(seconds=settings.WORKER_STALLED_SECONDS + 60))
        async def refresh(**kwargs):
            stalled = await original(**kwargs)
            await manager.update_heartbeat(worker)
            return stalled
        with patch.object(manager, "get_stalled_jobs", side_effect=refresh):
            self.recover()
        self.assertEqual(ProcrastinateJob.objects.get(pk=job.id).status, "doing")

    def test_live_resource_lock_blocks_recovery_despite_expired_heartbeat(self):
        attempt = self.prepare()
        job, _ = self.claim()
        held, release = Event(), Event()
        def hold():
            try:
                from analysis.workflow import _resource_lock
                with _resource_lock(attempt.job.target.resource_id):
                    held.set()
                    if not release.wait(10):
                        raise TimeoutError("Fictional gate timeout")
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(hold)
            try:
                self.assertTrue(held.wait(5))
                self.recover()
                self.assertEqual(ProcrastinateJob.objects.get(pk=job.id).status, "doing")
            finally:
                release.set()
            future.result(timeout=15)
        self.recover()
        self.assertEqual(ProcrastinateJob.objects.get(pk=job.id).status, "todo")

    def test_pruned_worker_and_concurrent_recovery_retry_once(self):
        self.prepare()
        job, worker = self.claim()
        self.assertIn(worker, async_to_sync(app.job_manager.prune_stalled_workers)(settings.WORKER_STALLED_SECONDS))
        barrier = Barrier(2, timeout=10)
        def recover():
            try:
                barrier.wait()
                self.recover()
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(recover) for _ in range(2)]
            for future in futures:
                future.result(timeout=20)
        queued = ProcrastinateJob.objects.get(pk=job.id)
        self.assertEqual((queued.status, queued.attempts), ("todo", 1))

    def test_generic_recovery_cannot_blindly_retry_analysis(self):
        self.prepare()
        job, _ = self.claim()
        async_to_sync(recover_local_jobs.func)(timestamp=0)
        self.assertEqual(ProcrastinateJob.objects.get(pk=job.id).status, "doing")

    def test_pending_marker_with_committed_reservation_is_conservatively_uncertain(self):
        attempt = self.prepare()
        job, _ = self.claim()
        self.unknown_usage = True
        execute_attempt(attempt_id=attempt.pk)
        AnalysisAttempt.objects.filter(pk=attempt.pk).update(status="pending")
        self.recover()
        attempt.refresh_from_db()
        self.assertEqual(attempt.status, "uncertain")
        self.assertEqual(ProcrastinateJob.objects.get(pk=job.id).status, "failed")
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(LedgerMovement.objects.exclude(kind="reservation").exists())
