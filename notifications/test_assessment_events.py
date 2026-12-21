"""Assessment settlement with real PostgreSQL transactions and fictional evidence."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

import httpx
import psycopg
from django.db import connection
from django.test import TransactionTestCase, override_settings
from procrastinate.contrib.django.models import ProcrastinateJob

from analysis import test_acceptance, test_budget_races, test_incremental
from analysis.batches import decide_batch, request_batch
from analysis.dispatch import reprocess_job
from analysis.models import (
    AnalysisAttempt, Assessment, IncrementalVersion, LedgerAttempt, LedgerMovement, MovementKind,
)
from analysis.test_assessments import result
from analysis.workflow import _resource_lock, execute_attempt

from .models import (
    DeliveryAttempt, DeliveryStatus, EventKind, NotificationEvent, NotificationItem, NotificationPreferences,
)
from .test_events import activate


@override_settings(
    TELEGRAM_REAL_ENABLED=False, TELEGRAM_SENDER=False, TELEGRAM_TOKEN_FILE=None,
    TELEGRAM_PRIVATE_ORIGIN="", TELEGRAM_ALLOWED_HOST="",
)
class AssessmentEventTests(TransactionTestCase):
    # Reuse A06 page persistence, pricing and MockTransport without inheriting its tests.
    for _name in ("clean_queue", "configured_query", "reference", "changed", "start_query", "page",
                  "observe", "resource", "price", "context", "attempt", "initial", "assert_no_spending"):
        locals()[_name] = getattr(test_incremental.IncrementalTests, _name)
    del _name
    respond = test_acceptance.IncrementalAcceptanceTests.respond
    participate = test_budget_races.BudgetRaceTests.participate
    wait_for_blockers = test_budget_races.BudgetRaceTests.wait_for_blockers
    collect = test_budget_races.BudgetRaceTests.collect

    def setUp(self):
        test_incremental.IncrementalTests.setUp(self)
        self.outputs = {}
        self.usage = None
        for transport, method in ((httpx.HTTPTransport, "handle_request"),
                                  (httpx.AsyncHTTPTransport, "handle_async_request")):
            blocked = self.enterContext(patch.object(transport, method, side_effect=httpx.ConnectError("Offline")))
            self.addCleanup(blocked.assert_not_called)

    def assert_silent(self):
        self.assertFalse(NotificationItem.objects.exists())
        self.assertFalse(NotificationEvent.objects.exists())

    def test_settlement_records_a_pending_alert_without_sender_or_delivery_job(self):
        preferences = activate(NotificationPreferences())
        self.observe(self.changed())
        attempt = self.attempt()
        version = attempt.job.incremental_version
        queued = set(ProcrastinateJob.objects.values_list("pk", flat=True))
        with patch("notifications.config.load_sender_config", side_effect=AssertionError) as sender:
            outcome = execute_attempt(attempt_id=attempt.pk)
        sender.assert_not_called()
        self.assertEqual((outcome.status, outcome.reason), ("completed", "billed"))
        totals = LedgerAttempt.objects.get().period.ledger_totals()
        self.assertEqual((totals.consumed_usd, totals.reserved_usd), (2, 0))
        assessment = Assessment.objects.get()
        self.assertEqual((assessment.result["priority"], assessment.result["confidence"]), ("high", "low"))
        item = NotificationItem.objects.get()
        self.assertEqual((item.company, item.resource, item.assessment, item.batch_member),
                         (self.company, version.resource, assessment, None))
        self.assertEqual(item.evidence_version, version.evidence_version)
        event = NotificationEvent.objects.get()
        self.assertEqual((event.item, event.kind, event.status), (item, EventKind.ALERT, DeliveryStatus.PENDING))
        self.assertEqual(event.recipient, preferences.confirmed_recipient)
        self.assertFalse(DeliveryAttempt.objects.exists())
        self.assertSetEqual(set(ProcrastinateJob.objects.values_list("pk", flat=True)), queued)

    def test_a04_rejection_has_no_assessment_or_notification(self):
        activate(NotificationPreferences())
        batch = request_batch(
            company_source_id=self.source.pk, estimate=self.price(IncrementalVersion.objects.all()),
            conditions=self.conditions, request_id=uuid4(),
        )
        decide_batch(batch_id=batch.pk, company_id=self.company.pk, action="rejected")
        self.assertFalse(AnalysisAttempt.objects.exists())
        self.assertFalse(Assessment.objects.exists())
        self.assert_no_spending()
        self.assert_silent()

    def test_accepted_initial_batch_keeps_exact_members_for_summary_only(self):
        activate(NotificationPreferences())
        self.outputs[self.resource("hours").pk] = result(priority="critical")
        batch = self.initial()
        self.assertEqual(NotificationItem.objects.count(), 2)
        for member in batch.members.all():
            item = NotificationItem.objects.get(batch_member=member)
            self.assertTrue(item.assessment.automatic)
            self.assertEqual(item.assessment.observation_id, member.observation_id)
            self.assertEqual(item.resource_id, member.resource_id)
        self.assertFalse(NotificationEvent.objects.exists())

    def test_a06_repeat_change_and_new_resource_keep_one_item_per_version(self):
        activate(NotificationPreferences())
        self.initial()
        self.observe(self.hours, self.contact)
        self.assertEqual((len(self.calls), NotificationItem.objects.count()), (2, 2))
        self.assertFalse(NotificationEvent.objects.exists())

        self.observe(self.hours, self.changed(), self.visits)
        self.outputs[self.resource("visits").pk] = result(priority="medium", confidence="high")
        changed, new = self.attempt(), self.attempt("visits")
        for attempt in (changed, new):
            self.assertEqual(execute_attempt(attempt_id=attempt.pk).status, "completed")
        self.observe(self.hours, self.changed(), self.visits)
        for attempt in (changed, new):
            self.assertEqual(execute_attempt(attempt_id=attempt.pk).reason, "redelivery")
        self.assertEqual((len(self.calls), Assessment.objects.count(), NotificationItem.objects.count()), (4, 4, 4))
        items = NotificationItem.objects.filter(batch_member__isnull=True)
        self.assertCountEqual(items.values_list("resource_id", "evidence_version"), [
            (target.resource_id, target.evidence_version) for target in (changed.job.target, new.job.target)
        ])
        self.assertEqual(NotificationEvent.objects.get().item, items.get(resource=self.resource("contact")))

    def test_newer_change_during_evaluation_does_not_redirect_the_alert(self):
        activate(NotificationPreferences())
        self.observe(self.changed())
        first = self.attempt()
        respond = self.respond

        def receive_change(*args):
            response = respond(*args)
            self.observe(self.changed(3))
            return response

        with patch.object(self, "respond", side_effect=receive_change):
            self.assertEqual(execute_attempt(attempt_id=first.pk).status, "completed")
        latest = self.attempt()
        self.assertNotEqual(first.pk, latest.pk)
        item = NotificationEvent.objects.get().item
        self.assertEqual(item.evidence_version, first.job.target.evidence_version)
        self.assertEqual(item.assessment.observation_id, first.job.target.observation_id)
        self.assertEqual(execute_attempt(attempt_id=latest.pk).status, "completed")
        self.assertCountEqual(NotificationEvent.objects.values_list("item__evidence_version", flat=True),
                              [first.job.target.evidence_version, latest.job.target.evidence_version])

    def test_disabled_preferences_then_replay_and_manual_comparison_stay_silent(self):
        preferences = activate(NotificationPreferences())
        preferences.enabled = False
        preferences.save()
        self.observe(self.changed())
        first = self.attempt()
        self.assertEqual(execute_attempt(attempt_id=first.pk).status, "completed")
        self.assert_silent()
        preferences.enabled = True
        preferences.save()
        self.assertEqual(execute_attempt(attempt_id=first.pk).reason, "redelivery")
        manual = reprocess_job(job_id=first.job_id, company_id=self.company.pk, request_id=uuid4())
        self.assertEqual(execute_attempt(attempt_id=manual.pk).status, "completed")
        self.assertCountEqual(Assessment.objects.values_list("automatic", flat=True), [True, False])
        self.assert_silent()

    def test_missing_preferences_or_unreadable_destination_do_not_block_settlement(self):
        self.observe(self.changed(), self.visits)
        self.assertEqual(execute_attempt(attempt_id=self.attempt().pk).reason, "billed")
        self.assertFalse(NotificationPreferences.objects.exists())
        activate(NotificationPreferences())
        with self.settings(CREDENTIALS_MASTER_KEY_FILE=None):
            self.assertEqual(execute_attempt(attempt_id=self.attempt("visits").pk).reason, "billed")
        self.assertEqual(Assessment.objects.count(), 2)
        self.assert_silent()

    def test_failure_after_insert_rolls_back_assessment_charge_and_alert_together(self):
        activate(NotificationPreferences())
        self.observe(self.changed())
        attempt = self.attempt()
        save = AnalysisAttempt.save
        before_commit = []

        def fail_on_completion(instance, *args, **kwargs):
            save(instance, *args, **kwargs)
            if instance.status == AnalysisAttempt.Status.COMPLETED:
                before_commit.append((
                    connection.in_atomic_block, Assessment.objects.count(), NotificationItem.objects.count(),
                    NotificationEvent.objects.count(), LedgerMovement.objects.filter(kind=MovementKind.CHARGE).exists(),
                ))
                raise RuntimeError("Simulated failure before commit")

        with patch.object(AnalysisAttempt, "save", new=fail_on_completion):
            outcome = execute_attempt(attempt_id=attempt.pk)
        self.assertEqual(before_commit, [(True, 1, 1, 1, True)])
        self.assertEqual((outcome.status, outcome.reason), ("uncertain", "reconciliation_required"))
        self.assertFalse(Assessment.objects.exists())
        self.assert_silent()
        self.assertCountEqual(LedgerMovement.objects.values_list("kind", flat=True), ["reservation", "reservation"])
        self.assertEqual(execute_attempt(attempt_id=attempt.pk).status, "uncertain")
        self.assertEqual(len(self.calls), 1)

    def test_two_workers_contending_for_one_version_settle_and_alert_once(self):
        activate(NotificationPreferences())
        self.observe(self.changed())
        attempt = self.attempt()
        self.observer = psycopg.connect(**connection.get_connection_params(), autocommit=True)
        self.addCleanup(self.observer.close)
        self.observer.execute("SET statement_timeout = '2s'")
        self.observer_pid = self.observer.info.backend_pid
        barrier, pids = Barrier(3, timeout=10), [None, None]
        with ThreadPoolExecutor(max_workers=2) as pool:
            with _resource_lock(attempt.job.target.resource_id):
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    blocker = cursor.fetchone()[0]
                futures = [pool.submit(self.participate, i, barrier, pids,
                                       lambda _: execute_attempt(attempt_id=attempt.pk)) for i in range(2)]
                barrier.wait()
                self.wait_for_blockers(pids, blocker)
            outcomes = self.collect(futures, pids)
        self.assertEqual([error for _, error in outcomes], [None, None])
        self.assertCountEqual([value.reason for value, _ in outcomes], ["billed", "redelivery"])
        self.assertEqual((len(self.calls), LedgerAttempt.objects.count(), Assessment.objects.count()), (1, 1, 1))
        self.assertEqual(NotificationEvent.objects.get().item, NotificationItem.objects.get())
