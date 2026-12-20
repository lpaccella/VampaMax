"""A15 with the real PostgreSQL queue/ledger and fictional Responses transport."""
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

import httpx
from django.db import connections, transaction
from django.test import SimpleTestCase, TransactionTestCase
from django.utils import timezone
from procrastinate.contrib.django import app
from procrastinate.contrib.django.models import ProcrastinateJob
from procrastinate.periodic import PeriodicDeferrer

from analysis import test_incremental as fixture
from analysis.budget import reserve, settle
from analysis.models import (AnalysisAttempt, Assessment, BudgetExhaustionEvent, BudgetPeriod,
                             LedgerAttempt, LedgerMovement, MonthlyBudget, PendingReservation)
from analysis.periods import increase_current_limit, open_period
from analysis.resume import RESUME_TICK_INTERVAL_SECONDS, resume_pending
from analysis.tasks import resume_tick
from analysis.test_estimates import workload
from analysis.workflow import execute_attempt


class ResumeRegistrationTests(SimpleTestCase):
    def test_tick_registered_on_maintenance_with_periodic_queue_lock(self):
        task = app.tasks["analysis.resume_tick"]
        self.assertEqual(task.queue, "maintenance")
        self.assertEqual(task.queueing_lock, "analysis.resume_tick")
        deferrer = PeriodicDeferrer(app.periodic_registry)
        minute = int(datetime(2027, 1, 1, tzinfo=UTC).timestamp())
        latest = minute + RESUME_TICK_INTERVAL_SECONDS
        matching = [(periodic.task, timestamp) for periodic, timestamp
                    in deferrer.get_previous_tasks(at=latest + .5) if periodic.task.name == task.name]
        self.assertEqual(matching, [(task, latest)])
        self.assertEqual(list(deferrer.get_previous_tasks(at=latest + .75)), [])


class ResumeTests(TransactionTestCase):
    for _name in ("clean_queue", "configured_query", "reference", "changed", "start_query", "page",
                  "observe", "resource", "price", "context", "attempt"):
        locals()[_name] = getattr(fixture.IncrementalTests, _name)
    del _name

    def setUp(self):
        fixture.IncrementalTests.setUp(self)
        self.load = workload(input_token_cap=5000, output_token_cap=1000)
        MonthlyBudget.objects.update(limit_usd=Decimal(10))
        self.old = open_period(timezone.now())
        first = reserve(period_id=self.old.pk, company_id=self.company.pk, work_id=uuid4(),
                        attempt_number=1, amounts_usd={"ai": Decimal(7)})
        settle(attempt_id=first.attempt_id, outcome="billed", amounts_usd={"ai": Decimal(6)})
        self.observe(self.changed())
        self.waiting = self.attempt()
        self.assertEqual(execute_attempt(attempt_id=self.waiting.pk).reason, "budget_unavailable")
        self.finish_queue(self.waiting)
        self.assertEqual(self.old.available_usd(), Decimal(4))
        self.assertEqual(PendingReservation.objects.get().amounts_usd["ai"], "7.000000")

    def respond(self, request, attempt, target, version):
        response = fixture.IncrementalTests.respond(self, request, attempt, target, version)
        body = response.json()
        body["usage"] = {"input_tokens": 5000, "output_tokens": 1000, "total_tokens": 6000,
                         "input_tokens_details": {"cached_tokens": 0}}
        return httpx.Response(200, json=body)

    def finish_queue(self, attempt):
        attempt.refresh_from_db()
        ProcrastinateJob.objects.filter(pk=attempt.queue_id).update(status="succeeded")

    def deliver(self, attempt=None):
        attempt = attempt or self.waiting
        attempt.refresh_from_db()
        queued = ProcrastinateJob.objects.get(pk=attempt.queue_id)
        self.assertEqual(queued.args, {"attempt_id": attempt.pk})
        self.assertEqual(queued.queue_name, "analysis")
        result = execute_attempt(**queued.args)
        self.finish_queue(attempt)
        return result

    def tick(self):
        resume_tick(timestamp=int(timezone.now().timestamp()))

    def assert_once(self, period, available):
        ledger = LedgerAttempt.objects.get(work_id=self.waiting.job_id)
        self.assertEqual(ledger.period_id, period.pk)
        self.assertEqual(LedgerMovement.objects.filter(attempt=ledger, concept="ai", kind="reservation").count(), 1)
        self.assertEqual(LedgerMovement.objects.get(attempt=ledger, concept="ai", kind="charge").amount_usd, 7)
        self.assertEqual(period.available_usd(), available)
        self.assertEqual((len(self.calls), Assessment.objects.count()), (1, 1))
        self.assertFalse(PendingReservation.objects.filter(resolved_at__isnull=True).exists())
        self.assertIsNotNone(BudgetExhaustionEvent.objects.get().resolved_at)

    def test_a15_increase_to_thirteen_resumes_once_and_leaves_zero(self):
        self.assertEqual(increase_current_limit(limit_usd=Decimal(13)).pk, self.old.pk)
        self.tick()
        self.tick()
        self.assertEqual(self.deliver().status, "completed")
        self.tick()
        self.assertEqual(execute_attempt(attempt_id=self.waiting.pk).status, "completed")
        self.old.refresh_from_db()
        self.assert_once(self.old, Decimal(0))
        self.assertEqual(MonthlyBudget.objects.get().limit_usd, 10)

    def test_a15_renewal_at_midnight_utc_keeps_six_historical(self):
        following = (timezone.now().replace(day=28) + timedelta(days=4)).replace(
            day=1, hour=0, minute=0, second=0, microsecond=0)
        with patch("django.utils.timezone.now", return_value=following - timedelta(microseconds=1)):
            self.tick()
            self.assertEqual(self.deliver().reason, "budget_unavailable")
            self.assertEqual(BudgetPeriod.objects.count(), 1)
        with patch("django.utils.timezone.now", return_value=following):
            self.tick()
            self.tick()
            current = open_period(following)
            self.assertEqual(self.deliver().status, "completed")
            self.tick()
        self.assert_once(current, Decimal(3))
        self.assertEqual(self.old.ledger_totals().consumed_usd, 6)
        self.assertEqual(self.old.available_usd(), 4)

    def test_simultaneous_ticks_and_deliveries_create_one_charge_and_assessment(self):
        # Bypass immediate dispatch solely to force both periodic sessions to contend.
        BudgetPeriod.objects.filter(pk=self.old.pk).update(limit_usd=13)
        barrier = Barrier(2, timeout=10)
        def tick():
            try:
                barrier.wait()
                self.tick()
            finally:
                connections.close_all()
        before = ProcrastinateJob.objects.filter(task_name="analysis.deliver_analysis").count()
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(tick) for _ in range(2)]
            for future in futures:
                future.result(timeout=20)
        self.assertEqual(ProcrastinateJob.objects.filter(task_name="analysis.deliver_analysis").count(), before + 1)
        barrier.reset()
        def deliver():
            try:
                barrier.wait()
                return execute_attempt(attempt_id=self.waiting.pk).status
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(deliver) for _ in range(2)]
            self.assertEqual([future.result(timeout=20) for future in futures], ["completed", "completed"])
        self.old.refresh_from_db()
        self.assert_once(self.old, Decimal(0))

    def test_revoked_permission_waits_without_calls_or_reservations(self):
        self.denied.add(self.waiting.job.target.resource_id)
        increase_current_limit(limit_usd=Decimal(13))
        self.assertEqual(self.deliver().reason, "permission_unavailable")
        self.tick()
        self.assertEqual(self.deliver().reason, "permission_unavailable")
        self.assertEqual(self.calls, [])
        self.assertFalse(LedgerAttempt.objects.filter(work_id=self.waiting.job_id).exists())
        self.assertTrue(PendingReservation.objects.filter(resolved_at__isnull=True).exists())

    def test_latest_version_revalidated_and_superseded_budget_wait_resolved(self):
        self.observe(self.changed(3))
        latest = self.attempt()
        # New work is already queued; resume must neither duplicate nor retain the old wait.
        increase_current_limit(limit_usd=Decimal(13))
        wait = PendingReservation.objects.get(resolved_at__isnull=True)
        self.assertEqual(wait.work_id, latest.job_id)
        self.assertEqual(self.deliver(latest).status, "completed")
        self.assertFalse(PendingReservation.objects.filter(resolved_at__isnull=True).exists())
        self.tick()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(Assessment.objects.get().observation_id, latest.job.target.observation_id)
        self.assertFalse(LedgerAttempt.objects.filter(work_id=self.waiting.job_id).exists())

    def test_latest_version_still_short_of_budget_keeps_the_same_episode(self):
        event = BudgetExhaustionEvent.objects.get()
        self.observe(self.changed(3))
        latest = self.attempt()
        self.tick()
        self.assertEqual(self.deliver(latest).reason, "budget_unavailable")
        self.assertEqual(BudgetExhaustionEvent.objects.count(), 1)
        self.assertEqual(PendingReservation.objects.get(resolved_at__isnull=True).event_id, event.pk)
        self.assertEqual(self.calls, [])

    def test_enqueue_failure_rolls_back_queue_identifier_and_tick_recovers_limit_change(self):
        previous = self.waiting.queue_id
        task = app.tasks["analysis.deliver_analysis"]
        original = task.defer
        before = ProcrastinateJob.objects.count()
        def fail(**kwargs):
            original(**kwargs)
            raise RuntimeError("Fictional enqueue failure")
        with patch.object(task, "defer", side_effect=fail), self.assertRaises(RuntimeError):
            increase_current_limit(limit_usd=Decimal(13))
        self.waiting.refresh_from_db()
        self.assertEqual(self.waiting.queue_id, previous)
        self.assertEqual(ProcrastinateJob.objects.count(), before)
        self.assertEqual(BudgetPeriod.objects.get(pk=self.old.pk).limit_usd, 13)
        self.tick()
        self.assertEqual(self.deliver().status, "completed")

    def test_uncertain_commitment_and_late_bill_stay_in_original_period(self):
        increase_current_limit(limit_usd=Decimal(13))
        self.unknown_usage = True
        with patch.object(self, "respond", side_effect=lambda *args: fixture.IncrementalTests.respond(self, *args)):
            self.assertEqual(self.deliver().status, "uncertain")
        ledger = LedgerAttempt.objects.get(work_id=self.waiting.job_id)
        before = ProcrastinateJob.objects.count()
        following = (timezone.now().replace(day=28) + timedelta(days=4)).replace(
            day=1, hour=0, minute=0, second=0, microsecond=0)
        with patch("django.utils.timezone.now", return_value=following):
            self.tick()
            current = open_period(following)
            self.assertEqual(ProcrastinateJob.objects.count(), before)
            self.assertEqual(self.old.ledger_totals().reserved_usd, 7)
            self.assertEqual(current.available_usd(), 10)
            settle(attempt_id=ledger.pk, outcome="billed", amounts_usd={"ai": Decimal(6), "ocr": Decimal(0)})
        self.assertEqual(self.old.ledger_totals().consumed_usd, 12)
        self.assertEqual(self.old.ledger_totals().reserved_usd, 0)
        self.assertEqual(current.available_usd(), 10)
        self.assertEqual(len(self.calls), 1)

    def test_active_delivery_is_not_queued_again_and_shared_database_is_required(self):
        from django.core.exceptions import ImproperlyConfigured
        from django.test import override_settings

        BudgetPeriod.objects.filter(pk=self.old.pk).update(limit_usd=13)
        self.tick()
        self.waiting.refresh_from_db()
        ProcrastinateJob.objects.filter(pk=self.waiting.queue_id).update(status="doing")
        before = ProcrastinateJob.objects.count()
        self.tick()
        self.assertEqual(ProcrastinateJob.objects.count(), before)
        with override_settings(PROCRASTINATE_DATABASE_ALIAS="other"), self.assertRaises(ImproperlyConfigured):
            resume_pending()
        self.assertEqual(self.calls, [])

    def test_invalid_or_decreased_limit_rejected_and_unlimited_is_explicit(self):
        for value in (Decimal(9), Decimal("NaN"), Decimal("1.0000001"), 13):
            with self.subTest(value=value), self.assertRaises(ValueError):
                increase_current_limit(limit_usd=value)
        increase_current_limit(limit_usd=None)
        self.assertEqual(self.deliver().status, "completed")
        self.assertIsNone(open_period(timezone.now()).available_usd())

    def test_outer_rollback_preserves_limit_and_never_queues_resume(self):
        before = ProcrastinateJob.objects.count()
        with self.assertRaises(RuntimeError), transaction.atomic():
            increase_current_limit(limit_usd=Decimal(13))
            raise RuntimeError("Fictional owner transaction rollback")
        self.assertEqual(BudgetPeriod.objects.get(pk=self.old.pk).limit_usd, 10)
        self.assertEqual(ProcrastinateJob.objects.count(), before)
