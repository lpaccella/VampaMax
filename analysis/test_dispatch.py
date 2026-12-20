"""Real PostgreSQL queue/commit evidence; no live provider or content access."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import json
import subprocess
import sys
from threading import Barrier, Event
from time import monotonic
from unittest.mock import patch
from uuid import uuid4

import psycopg
from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.db import IntegrityError, connection, connections, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from procrastinate.contrib.django import app
from procrastinate.contrib.django.models import ProcrastinateJob
from procrastinate.exceptions import ConnectorException

from analysis.budget import reserve
from analysis.dispatch import dispatch_accepted_batch, reprocess_job
from analysis.models import (AnalysisAttempt, AnalysisJob, Assessment, BatchDecision,
                             BudgetPeriod, LedgerAttempt, LedgerMovement, MonthlyBudget)
from analysis.test_batches import BatchFixtures, MARKER
from analysis.test_estimates import AT
from companies.models import Company
from content.models import DownloadAttempt, PermissionEvent

TASK = "analysis.deliver_analysis"


class DispatchTests(BatchFixtures, TransactionTestCase):
    def setUp(self):
        super().setUp()
        # Procrastinate tables are unmanaged and skipped by Django's test flush.
        self.clear_queue()
        baseline = set(ProcrastinateJob.objects.values_list("pk", flat=True))
        self.addCleanup(self.clear_new_queue_rows, baseline)
        self.observer = psycopg.connect(**connection.get_connection_params(), autocommit=True)
        self.addCleanup(self.observer.close)
        self.observer.execute("SET statement_timeout = '2s'")

    def clear_queue(self):
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM procrastinate_jobs WHERE task_name = %s", [TASK])

    def clear_new_queue_rows(self, baseline):
        # A real worker also inserts periodic jobs on other queues. Remove only
        # rows created during this test, so later migration tests see no residue.
        created = list(set(ProcrastinateJob.objects.values_list("pk", flat=True)) - baseline)
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM procrastinate_jobs WHERE id = ANY(%s)", [created])

    def observed(self):
        return tuple(self.observer.execute(sql).fetchone()[0] for sql in (
            "SELECT count(*) FROM analysis_batchdecision",
            "SELECT count(*) FROM analysis_analysisjob",
            "SELECT count(*) FROM analysis_analysisattempt",
            "SELECT count(*) FROM procrastinate_jobs WHERE task_name = 'analysis.deliver_analysis'",
        ))

    def accepted_job(self):
        batch = self.request()
        self.decide(batch)
        return batch, AnalysisJob.objects.filter(member__batch=batch).first()

    def assert_no_spending(self):
        for model in (LedgerAttempt, LedgerMovement, Assessment, DownloadAttempt, PermissionEvent):
            self.assertEqual(model.objects.count(), 0, model.__name__)

    def test_two_eligible_commit_with_acceptance_and_identifier_only_queue(self):
        batch = self.request()
        self.assertEqual(self.observed(), (0, 0, 0, 0))
        with transaction.atomic():
            self.decide(batch)
            self.assertEqual(AnalysisJob.objects.count(), 2)
            self.assertEqual(AnalysisAttempt.objects.count(), 2)
            self.assertEqual(ProcrastinateJob.objects.filter(task_name=TASK).count(), 2)
            self.assertEqual(self.observed(), (0, 0, 0, 0))
        self.assertEqual(self.observed(), (1, 2, 2, 2))
        for job in AnalysisJob.objects.select_related("member__batch"):
            self.assertTrue(job.member.eligible)
            self.assertEqual(job.member.batch_id, batch.pk)
            self.assertEqual(job.member.batch.version, 1)
            attempt = job.attempts.get()
            self.assertEqual((attempt.number, attempt.request_id, attempt.status),
                             (1, batch.request_id, "pending"))
            queued = ProcrastinateJob.objects.get(pk=attempt.queue_id)
            self.assertEqual((queued.task_name, queued.queue_name, queued.status), (TASK, "analysis", "todo"))
            self.assertEqual(queued.args, {"attempt_id": attempt.pk})
            self.assertIs(type(queued.args["attempt_id"]), int)
            self.assertNotIn(MARKER, json.dumps(queued.args))
            self.assertEqual(attempt.created_at.utcoffset().total_seconds(), 0)
        self.assert_no_spending()

    def test_double_post_keeps_two_jobs_and_two_attempts(self):
        batch = self.request()
        self.client.force_login(get_user_model().objects.create_user(username="fictional-owner"))
        url = reverse("analysis:batch", args=[self.company.pk, batch.pk])
        for _ in range(2):
            self.assertEqual(self.client.post(url, {"action": "accepted"}).status_code, 302)
        self.assertEqual(self.observed(), (1, 2, 2, 2))
        self.assert_no_spending()

    def test_rejection_and_pending_member_do_not_dispatch(self):
        batch = self.request()
        with self.assertRaises(ValueError):
            dispatch_accepted_batch(batch_id=batch.pk, company_id=self.company.pk)
        self.decide(batch, "rejected")
        self.assertEqual(self.observed(), (1, 0, 0, 0))
        with self.assertRaises(ValueError):
            dispatch_accepted_batch(batch_id=batch.pk, company_id=self.company.pk)
        self.assert_no_spending()

    def test_error_after_second_real_enqueue_rolls_back_acceptance_jobs_and_queue(self):
        batch = self.request()
        task = app.tasks[TASK]
        original = task.defer
        calls = []

        def fail(**kwargs):
            queue_id = original(**kwargs)
            calls.append(queue_id)
            if len(calls) == 2:
                raise RuntimeError("Fictional enqueue failure")
            return queue_id

        with patch.object(task, "defer", side_effect=fail), self.assertRaises(RuntimeError):
            self.decide(batch)
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.observed(), (0, 0, 0, 0))
        self.assertEqual(type(batch).objects.get(pk=batch.pk).status, "pending")
        self.decide(batch)
        self.assertEqual(self.observed(), (1, 2, 2, 2))

    def test_database_rejection_of_queue_insertion_rolls_back_acceptance(self):
        batch = self.request()
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("ALTER TABLE procrastinate_jobs ADD CONSTRAINT dispatch_test_reject "
                               "CHECK (task_name <> 'analysis.deliver_analysis') NOT VALID")
            with self.assertRaises(ConnectorException):
                self.decide(batch)
            self.assertEqual(AnalysisJob.objects.count(), 0)
            self.assertFalse(BatchDecision.objects.exists())
            transaction.set_rollback(True)
        self.assertEqual(self.observed(), (0, 0, 0, 0))

    def test_outer_transaction_rollback_removes_every_dispatch_row(self):
        batch = self.request()
        with self.assertRaises(RuntimeError), transaction.atomic():
            self.decide(batch)
            raise RuntimeError("Fictional outer rollback")
        self.assertEqual(self.observed(), (0, 0, 0, 0))

    def test_task_discovery_works_in_fresh_django_process_without_test_imports(self):
        code = (
            "import django, sys; django.setup(); "
            "from procrastinate.contrib.django import app; "
            "assert 'analysis.tasks' in sys.modules; "
            "assert 'analysis.deliver_analysis' in app.tasks; print('discovered')"
        )
        completed = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=20)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout.strip(), "discovered")

    def test_real_worker_and_redelivery_leave_application_pending_without_effects(self):
        batch, job = self.accepted_job()
        with (patch("analysis.budget.reserve") as budget,
              patch("analysis.provider.evaluate") as provider,
              patch("httpx.Client.send") as network,
              patch("httpx.AsyncClient.send") as async_network):
            call_command("procrastinate", "worker", "--one-shot", "--queues=analysis")
            attempt = job.attempts.get()
            self.assertIsNotNone(attempt.delivered_at)
            delivered_at = attempt.delivered_at
            for _ in range(2):
                app.tasks[TASK].func(attempt_id=attempt.pk)
            attempt.refresh_from_db()
            self.assertEqual(attempt.delivered_at, delivered_at)
            self.assertEqual(attempt.status, "pending")
            self.assertEqual(ProcrastinateJob.objects.get(pk=attempt.queue_id).status, "succeeded")
            self.assertFalse(self.decide(batch).created)
            for mocked in (budget, provider, network, async_network):
                mocked.assert_not_called()
        self.assertEqual(self.observed(), (1, 2, 2, 2))
        self.assert_no_spending()

    def test_explicit_reprocessing_reuses_work_and_increments_attempt_once(self):
        batch, job = self.accepted_job()
        first = job.attempts.get()
        # Simulate a terminal result from the later executor; delivery does not
        # set this state in 6.14, nor grant permission to execute a new attempt.
        AnalysisAttempt.objects.filter(pk=first.pk).update(status="completed")
        request_id = uuid4()
        second = reprocess_job(job_id=job.pk, company_id=self.company.pk, request_id=request_id)
        replay = reprocess_job(job_id=job.pk, company_id=self.company.pk, request_id=request_id)
        self.assertEqual(second.pk, replay.pk)
        self.assertEqual((second.job_id, second.number, second.status), (job.pk, 2, "pending"))
        self.assertNotEqual(second.queue_id, first.queue_id)
        self.assertFalse(self.decide(batch).created)
        self.assertEqual(self.observed(), (1, 2, 3, 3))
        self.assert_no_spending()

    def test_pending_uncertain_and_unsettled_attempts_block_reprocessing(self):
        _, job = self.accepted_job()
        attempt = job.attempts.get()
        for status in ("pending", "uncertain"):
            AnalysisAttempt.objects.filter(pk=attempt.pk).update(status=status)
            with self.assertRaises(ValueError):
                reprocess_job(job_id=job.pk, company_id=self.company.pk, request_id=uuid4())
        AnalysisAttempt.objects.filter(pk=attempt.pk).update(status="failed")
        budget = MonthlyBudget.objects.create(limit_usd=Decimal(10))
        period = BudgetPeriod.objects.create(budget=budget, month=AT.date().replace(day=1), limit_usd=Decimal(10))
        reserve(period_id=period.pk, company_id=self.company.pk, work_id=job.pk,
                attempt_number=1, amounts_usd={"ai": Decimal(3)})
        with self.assertRaisesRegex(ValueError, "reservation"):
            reprocess_job(job_id=job.pk, company_id=self.company.pk, request_id=uuid4())
        self.assertEqual(self.observed(), (1, 2, 2, 2))

    def test_reprocessing_queue_failure_is_atomic(self):
        _, job = self.accepted_job()
        job.attempts.update(status="failed")
        with patch.object(app.tasks[TASK], "defer", side_effect=RuntimeError("Fictional failure")):
            with self.assertRaises(RuntimeError):
                reprocess_job(job_id=job.pk, company_id=self.company.pk, request_id=uuid4())
        self.assertEqual(self.observed(), (1, 2, 2, 2))

    def test_foreign_company_and_invalidated_acceptance_cannot_dispatch_or_reprocess(self):
        batch, job = self.accepted_job()
        other = Company.objects.create(name="Fictional Other")
        with self.assertRaises(type(batch).DoesNotExist):
            dispatch_accepted_batch(batch_id=batch.pk, company_id=other.pk)
        with self.assertRaises(AnalysisJob.DoesNotExist):
            reprocess_job(job_id=job.pk, company_id=other.pk, request_id=uuid4())
        self.invalidate(batch)
        for operation in (
            lambda: dispatch_accepted_batch(batch_id=batch.pk, company_id=self.company.pk),
            lambda: reprocess_job(job_id=job.pk, company_id=self.company.pk, request_id=uuid4()),
        ):
            with self.assertRaises(ValueError):
                operation()
        self.assertEqual(self.observed(), (1, 2, 2, 2))

    @override_settings(PROCRASTINATE_DATABASE_ALIAS="another")
    def test_different_queue_connection_is_rejected_before_acceptance(self):
        batch = self.request()
        with self.assertRaises(ImproperlyConfigured):
            self.decide(batch)
        self.assertEqual(self.observed(), (0, 0, 0, 0))

    def test_new_batch_version_has_distinct_work_without_overwriting_old_attempts(self):
        batch, job = self.accepted_job()
        self.invalidate(batch)
        second = self.request(previous_id=batch.pk)
        self.decide(second)
        self.assertEqual(self.observed(), (2, 4, 4, 4))
        self.assertEqual(job.member.batch_id, batch.pk)
        self.assertEqual(job.attempts.get().number, 1)
        self.assertEqual(AnalysisJob.objects.filter(member__batch=second).count(), 2)

    def test_database_guards_work_and_attempt_identities(self):
        _, job = self.accepted_job()
        first = job.attempts.get()
        with self.assertRaises(IntegrityError), transaction.atomic():
            AnalysisJob.objects.create(member=job.member)
        for number, request_id in ((1, uuid4()), (2, first.request_id), (0, uuid4())):
            with self.subTest(number=number), self.assertRaises(IntegrityError), transaction.atomic():
                AnalysisAttempt.objects.create(job=job, number=number, request_id=request_id)

    def test_concurrent_acceptance_commits_only_two_jobs(self):
        batch = self.request()
        barrier = Barrier(3)
        pids = [None, None]

        def accept(index):
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '10s'")
                    cursor.execute("SELECT pg_backend_pid()")
                    pids[index] = cursor.fetchone()[0]
                barrier.wait(timeout=5)
                return self.decide(batch).created
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            with transaction.atomic():
                type(self.source).objects.select_for_update().get(pk=self.source.pk)
                futures = [pool.submit(accept, index) for index in range(2)]
                barrier.wait(timeout=5)
                deadline = monotonic() + 5
                while monotonic() < deadline:
                    if all(self.observer.execute("SELECT pg_blocking_pids(%s)", [pid]).fetchone()[0]
                           for pid in pids):
                        break
                    Event().wait(0.01)
                else:
                    self.fail("Both acceptances must contend on the source lock.")
            outcomes = [future.result(timeout=15) for future in futures]
        self.assertCountEqual(outcomes, [True, False])
        self.assertEqual(len(set(pids)), 2)
        self.assertEqual(self.observed(), (1, 2, 2, 2))
