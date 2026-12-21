"""PostgreSQL recovery, bounded delivery and owner review with fictional exchanges."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, timedelta
from threading import Barrier, Event
from unittest.mock import patch

import httpx
import psycopg
from asgiref.sync import async_to_sync
from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ImproperlyConfigured, PermissionDenied, ValidationError
from django.core.management import call_command
from django.db import connection, connections, transaction
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from procrastinate.contrib.django import app
from procrastinate.contrib.django.models import ProcrastinateEvent, ProcrastinateJob, ProcrastinateWorker
from procrastinate.jobs import Status

from analysis import test_budget_races
from inbox.test_fixtures import create_inbox_scenario
from jobs.recovery import recover_local_jobs
from jobs.testing import clean_created_queue_rows_after_test

from .dispatch import enqueue_pending
from .models import (
    DeliveryAttempt, DeliveryError, DeliveryResolution, DeliveryResult, DeliveryStatus,
    NotificationEvent, NotificationItem, NotificationPreferences,
)
from .recovery import ResolutionConflict, _enqueue_retry, recover_deliveries, resolve_uncertain
from .tasks import deliver_notification, notification_tick
from .test_events import activate
from .test_fixtures import DeliveryTransport


SECOND = timedelta(seconds=1)


@override_settings(
    TELEGRAM_SENDER=True, TELEGRAM_REAL_ENABLED=True, TELEGRAM_TOKEN_FILE=None,
    TELEGRAM_ALLOWED_HOST="inbox.private.example", TELEGRAM_PRIVATE_ORIGIN="https://inbox.private.example",
    INVENTORY_REAL_ENABLED=False,
)
class RecoveryTests(TransactionTestCase):
    participate = test_budget_races.BudgetRaceTests.participate
    wait_for_blockers = test_budget_races.BudgetRaceTests.wait_for_blockers
    collect = test_budget_races.BudgetRaceTests.collect

    def setUp(self):
        clean_created_queue_rows_after_test(self)
        scenario = create_inbox_scenario()
        self.owner = scenario.review.reviewer
        self.preferences = activate(NotificationPreferences())
        self.event = NotificationItem.record(
            preferences=self.preferences, assessment=scenario.h17_v2, alert=True,
        ).alert
        self.transport = DeliveryTransport()
        self.factory = self.enterContext(patch("notifications.tasks.httpx.HTTPTransport", return_value=self.transport))
        self.enterContext(patch("notifications.config._read_token", return_value="123:fictional_recovery"))

    @property
    def jobs(self):
        return ProcrastinateJob.objects.filter(
            task_name=deliver_notification.name, args={"event_id": self.event.pk},
        )

    def enqueue(self):
        with transaction.atomic():
            enqueue_pending(self.preferences, pk=self.event.pk)

    def claim(self):
        manager = app.job_manager
        worker = async_to_sync(manager.register_worker)()
        self.addCleanup(async_to_sync(manager.unregister_worker), worker)
        job = async_to_sync(manager.fetch_job)(queues=["notifications"], worker_id=worker)
        self.assertIsNotNone(job)
        self.assertEqual(self.jobs.get(pk=job.id).status, "doing")
        return job, worker

    def expire(self, worker):
        ProcrastinateWorker.objects.filter(pk=worker).update(
            last_heartbeat=timezone.now() - (settings.WORKER_STALLED_SECONDS + 60) * SECOND,
        )

    def deliver(self):
        deliver_notification(event_id=self.event.pk)

    def assert_uncertain(self, error):
        self.event.refresh_from_db()
        self.assertEqual(self.event.status, DeliveryStatus.UNCERTAIN)
        attempt = self.event.attempts.get()
        self.assertEqual((attempt.number, attempt.result, attempt.error_code), (1, DeliveryResult.UNCERTAIN, error))
        self.assertIsNotNone(attempt.possible_send_at)
        self.assertIs(attempt.finished_at.tzinfo, UTC)
        self.assertIsNone(attempt.message_id)
        self.assertIsNone(attempt.next_retry_at)
        self.assertFalse(self.jobs.filter(status="todo").exists())
        return attempt

    def assert_scheduled(self, seconds):
        self.event.refresh_from_db()
        self.assertEqual(self.event.status, DeliveryStatus.RETRY_WAIT)
        attempt = self.event.attempts.last()
        self.assertEqual(attempt.next_retry_at, attempt.finished_at + seconds * SECOND)
        self.assertIs(attempt.next_retry_at.tzinfo, UTC)
        job = self.jobs.get(status="todo")
        self.assertEqual(job.scheduled_at, attempt.next_retry_at)
        self.assertEqual(job.queueing_lock, f"notifications.event:{self.event.pk}")
        self.assertEqual(job.args, {"event_id": self.event.pk})
        return attempt

    def test_a17_real_queue_worker_loses_response_and_replays_without_resending(self):
        self.enqueue()
        self.transport.lose_next_response = True
        with self.assertNoLogs("httpx", level="DEBUG"):
            call_command("procrastinate", "worker", "--one-shot", "--queues=notifications")
            first = self.assert_uncertain(DeliveryError.TIMEOUT)
            self.assertEqual(self.transport.attempts, 1)
            self.assertFalse(DeliveryResolution.objects.exists())
            recover_deliveries()
            deliver_notification.defer(event_id=self.event.pk)
            call_command("procrastinate", "worker", "--one-shot", "--queues=notifications")
            recover_deliveries()
            self.deliver()
        self.assertEqual(self.assert_uncertain(DeliveryError.TIMEOUT), first)
        self.assertEqual(self.jobs.filter(status="succeeded").count(), 2)
        self.assertEqual((self.transport.attempts, self.factory.call_count), (1, 1))

    def test_crash_after_possible_send_stays_uncertain_after_pruning_and_generic_recovery(self):
        self.enqueue()
        job, worker = self.claim()
        self.transport.lose_next_response = True
        with patch("notifications.delivery._settle", side_effect=RuntimeError("Fictional interruption")):
            with self.assertRaises(RuntimeError):
                self.deliver()
        async_to_sync(app.job_manager.unregister_worker)(worker)
        async_to_sync(recover_local_jobs.func)(timestamp=0)
        self.assertEqual(self.jobs.get().status, "doing")
        tick_id = notification_tick.defer(timestamp=0)
        with self.settings(TELEGRAM_REAL_ENABLED=False):
            call_command("procrastinate", "worker", "--one-shot", "--queues=maintenance")
        self.assertEqual(ProcrastinateJob.objects.get(pk=tick_id).status, "succeeded")
        recover_deliveries()
        self.deliver()
        self.assert_uncertain(DeliveryError.INTERRUPTED)
        self.assertEqual(self.jobs.get().status, "failed")
        self.assertFalse(ProcrastinateEvent.objects.filter(job_id=job.id, type="deferred_for_retry").exists())
        self.assertEqual(self.transport.attempts, 1)

    def test_tick_replaces_unclaimed_work_once_without_spending_an_attempt(self):
        self.enqueue()
        job, worker = self.claim()
        self.expire(worker)
        with patch("notifications.tasks.timezone.now", return_value=self.event.item.assessment.assessed_at):
            notification_tick(timestamp=0)
            notification_tick(timestamp=0)
        self.assertEqual(self.jobs.get(pk=job.id).status, "failed")
        self.assertEqual(self.jobs.get(status="todo").args, {"event_id": self.event.pk})
        self.assertFalse(self.event.attempts.exists())
        self.factory.assert_not_called()

    def test_live_worker_then_abandonment_before_marker_schedules_one_safe_retry(self):
        self.enqueue()
        job, worker = self.claim()
        self.event.status = DeliveryStatus.SENDING
        self.event.save(update_fields=["status"])
        active = DeliveryAttempt.objects.create(event=self.event, number=1)
        recover_deliveries()
        self.assertEqual(self.jobs.get().status, "doing")
        self.assertEqual(self.event.attempts.get().result, DeliveryResult.ACTIVE)
        self.expire(worker)
        barrier = Barrier(2, timeout=10)

        def recover():
            try:
                barrier.wait()
                recover_deliveries()
            finally:
                connections.close_all()

        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(recover) for _ in range(2)]
            for future in futures:
                future.result(timeout=15)
        self.assertEqual(self.jobs.get(pk=job.id).status, "failed")
        first = self.assert_scheduled(30)
        self.assertEqual(active, first)
        self.assertIsNone(first.possible_send_at)
        self.assertEqual((first.result, first.error_code), (DeliveryResult.NOT_SENT, DeliveryError.INTERRUPTED))
        self.deliver()
        self.factory.assert_not_called()

    def test_expired_heartbeat_during_http_cannot_steal_active_delivery(self):
        self.enqueue()
        job, worker = self.claim()
        self.expire(worker)
        submitted, release = Event(), Event()

        def respond(request):
            submitted.set()
            if not release.wait(10):
                raise TimeoutError("Test response was not released.")
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 17}})

        def send():
            try:
                self.deliver()
            finally:
                connections.close_all()

        self.factory.return_value = httpx.MockTransport(respond)
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(send)
            try:
                self.assertTrue(submitted.wait(5))
                recover_deliveries()
                self.assertEqual(self.jobs.get().status, "doing")
                self.assertEqual(self.event.attempts.get().result, DeliveryResult.ACTIVE)
            finally:
                release.set()
            future.result(timeout=15)
        recover_deliveries()
        self.assertEqual(self.jobs.get(pk=job.id).status, "succeeded")
        self.assertEqual(self.event.attempts.get().message_id, 17)
        self.factory.assert_called_once()

    def test_locked_event_is_skipped_then_orphaned_marker_becomes_uncertain_even_when_disabled(self):
        with patch("notifications.delivery._settle", side_effect=RuntimeError("Fictional interruption")):
            with self.assertRaises(RuntimeError):
                self.deliver()
        with psycopg.connect(**connection.get_connection_params()) as other:
            other.execute("SELECT id FROM notifications_notificationevent WHERE id = %s FOR UPDATE", [self.event.pk])
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '1s'")
                recover_deliveries()
                self.assertEqual(self.event.attempts.get().result, DeliveryResult.ACTIVE)
        with self.settings(TELEGRAM_REAL_ENABLED=False):
            recover_deliveries()
        self.deliver()
        self.assert_uncertain(DeliveryError.INTERRUPTED)
        self.assertEqual(self.transport.attempts, 1)

    def test_429_larger_provider_wait_survives_recovery_early_replay_and_missing_job(self):
        def limited(request):
            return httpx.Response(429, headers={"Retry-After": "900"}, json={
                "ok": False, "error_code": 429, "parameters": {"retry_after": 73},
            })

        self.factory.return_value = httpx.MockTransport(limited)
        self.deliver()
        first = self.assert_scheduled(900)
        self.assertEqual((first.result, first.error_code), (DeliveryResult.REJECTED, DeliveryError.RATE_LIMITED))
        with patch("django.utils.timezone.now", return_value=first.next_retry_at - SECOND):
            self.deliver()
        self.factory.assert_called_once()
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM procrastinate_jobs WHERE id = %s", [self.jobs.get().pk])
        with self.settings(TELEGRAM_REAL_ENABLED=False):
            recover_deliveries()
        self.assertFalse(self.jobs.exists())
        recover_deliveries()
        recover_deliveries()
        self.assert_scheduled(900)
        self.factory.return_value = self.transport
        with patch("django.utils.timezone.now", return_value=first.next_retry_at):
            self.deliver()
        self.assertEqual(self.event.attempts.last().message_id, 1)
        self.assertEqual(self.transport.attempts, 1)

    def test_worker_safe_failures_back_off_and_stop_after_three_total_attempts(self):
        self.enqueue()
        now = timezone.now() - timedelta(hours=1)
        NotificationEvent.objects.filter(pk=self.event.pk).update(created_at=now)

        def fail(request):
            if self.factory.call_count == 1:
                raise httpx.ConnectTimeout("Fictional connection timeout")
            if self.factory.call_count == 2:
                raise httpx.ConnectError("Fictional connection failure")
            return httpx.Response(429, headers={"Retry-After": "90"})

        self.factory.return_value = httpx.MockTransport(fail)
        for wait in (30, 60, None):
            job, _ = self.claim()
            with patch("django.utils.timezone.now", return_value=now):
                deliver_notification(**self.jobs.get(pk=job.id).args)
            async_to_sync(app.job_manager.finish_job)(job, Status.SUCCEEDED, delete_job=False)
            if wait:
                now = self.assert_scheduled(wait).next_retry_at
        recover_deliveries()
        self.deliver()
        self.event.refresh_from_db()
        self.assertEqual(self.event.status, DeliveryStatus.FAILED)
        self.assertEqual(list(self.event.attempts.values_list("error_code", flat=True)), [
            DeliveryError.TIMEOUT_BEFORE_SEND, DeliveryError.CONNECTION_FAILED, DeliveryError.RATE_LIMITED,
        ])
        self.assertIsNone(self.event.attempts.last().next_retry_at)
        self.assertEqual(self.jobs.count(), 3)
        self.assertFalse(self.jobs.filter(status="todo").exists())
        self.assertEqual(self.factory.call_count, 3)

    def test_unrepresentable_retry_after_never_falls_back_to_shorter_wait(self):
        self.factory.return_value = httpx.MockTransport(
            lambda request: httpx.Response(429, headers={"Retry-After": str(10**30)}),
        )
        self.deliver()
        recover_deliveries()
        self.event.refresh_from_db()
        self.assertEqual(self.event.status, DeliveryStatus.FAILED)
        self.assertIsNone(self.event.attempts.get().next_retry_at)
        self.assertFalse(self.jobs.exists())

    def test_server_error_with_retry_after_does_not_authorize_another_request(self):
        self.factory.return_value = httpx.MockTransport(
            lambda request: httpx.Response(503, headers={"Retry-After": "30"}),
        )
        self.deliver()
        recover_deliveries()
        self.deliver()
        self.assert_uncertain(DeliveryError.SERVER_ERROR)
        self.factory.assert_called_once()

    def test_permanent_rejection_cannot_be_retried_or_closed_as_uncertain(self):
        self.factory.return_value = httpx.MockTransport(lambda request: httpx.Response(403))
        self.deliver()
        recover_deliveries()
        self.deliver()
        self.event.refresh_from_db()
        self.assertEqual(self.event.status, DeliveryStatus.FAILED)
        with self.assertRaises(ResolutionConflict):
            self.resolve(self.event.attempts.get())
        self.assertFalse(DeliveryResolution.objects.exists())
        self.assertFalse(self.jobs.exists())
        self.factory.assert_called_once()

    def test_rollback_of_retry_and_queue_preserves_only_the_possible_send_marker(self):
        self.factory.return_value = httpx.MockTransport(lambda request: httpx.Response(429))

        def rollback(event, attempt):
            _enqueue_retry(event, attempt)
            self.assert_scheduled(30)
            raise test_budget_races.ForcedRollback()

        with patch("notifications.recovery._enqueue_retry", side_effect=rollback):
            with self.assertRaises(test_budget_races.ForcedRollback):
                self.deliver()
        self.assertFalse(self.jobs.exists())
        self.assertEqual(self.event.attempts.get().result, DeliveryResult.ACTIVE)
        recover_deliveries()
        self.assert_uncertain(DeliveryError.INTERRUPTED)
        self.factory.assert_called_once()

    @override_settings(PROCRASTINATE_DATABASE_ALIAS="another")
    def test_split_database_is_rejected_before_claim(self):
        with self.assertRaises(ImproperlyConfigured):
            self.deliver()
        self.factory.assert_not_called()
        self.assertFalse(self.event.attempts.exists())

    def resolve(self, attempt, **changes):
        fields = dict(
            reviewer=self.owner, event_id=self.event.pk, attempt_id=attempt.pk,
            reason="Close without resending.", verification="Checked the private chat history.",
        )
        return resolve_uncertain(**(fields | changes))

    def test_resolution_requires_current_owner_exact_attempt_and_redacted_evidence(self):
        self.transport.lose_next_response = True
        self.deliver()
        attempt = self.assert_uncertain(DeliveryError.TIMEOUT)
        with self.assertRaises(PermissionDenied):
            self.resolve(attempt, reviewer=AnonymousUser())
        with self.assertRaises(ResolutionConflict):
            self.resolve(attempt, attempt_id=attempt.pk + 1)
        for changes in ({"reason": " "}, {"verification": ""}, {"verification": "message: fictional body"}):
            with self.assertRaises(ValidationError):
                self.resolve(attempt, **changes)
        type(self.owner).objects.filter(pk=self.owner.pk).update(is_active=False)
        with self.assertRaises(PermissionDenied):
            self.resolve(attempt)
        self.assertFalse(DeliveryResolution.objects.exists())

    def test_two_owner_sessions_and_repeated_resolution_keep_one_review_and_no_receipt(self):
        self.transport.lose_next_response = True
        self.deliver()
        attempt = self.assert_uncertain(DeliveryError.TIMEOUT)
        self.observer = psycopg.connect(**connection.get_connection_params(), autocommit=True)
        self.addCleanup(self.observer.close)
        self.observer_pid = self.observer.info.backend_pid
        barrier, pids = Barrier(3, timeout=10), [None, None]
        with ThreadPoolExecutor(2) as pool:
            with transaction.atomic():
                NotificationEvent.objects.select_for_update().get(pk=self.event.pk)
                blocker = connection.connection.info.backend_pid
                futures = [pool.submit(self.participate, i, barrier, pids, lambda _: self.resolve(attempt))
                           for i in range(2)]
                barrier.wait()
                self.wait_for_blockers(pids, blocker)
            outcomes = self.collect(futures, pids)
        review = DeliveryResolution.objects.get()
        self.assertCountEqual([(value, type(error) if error else None) for value, error in outcomes],
                              [(review, None), (None, ResolutionConflict)])
        self.assertEqual((review.attempt, review.reviewer), (attempt, self.owner))
        self.assertEqual((review.reason, review.verification),
                         ("Close without resending.", "Checked the private chat history."))
        self.assertIs(review.reviewed_at.tzinfo, UTC)
        self.assertGreaterEqual(review.reviewed_at, attempt.finished_at)
        with self.assertRaises(ResolutionConflict):
            self.resolve(attempt)
        recover_deliveries()
        self.deliver()
        self.assertEqual(self.assert_uncertain(DeliveryError.TIMEOUT), attempt)
        self.assertEqual(self.transport.attempts, 1)
