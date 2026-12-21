"""Committed delivery boundaries with PostgreSQL and in-memory Telegram exchanges."""

import json
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import UTC, timedelta
from threading import Barrier, Event
from unittest.mock import patch

import httpx
import psycopg
from django.core.exceptions import ImproperlyConfigured
from django.db import connection, connections, transaction
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from analysis import test_budget_races
from inbox.test_fixtures import create_inbox_scenario

from .delivery import _settle, deliver_event
from .messages import NotificationMessage
from .models import (
    DeliveryAttempt, DeliveryError, DeliveryResult, DeliveryStatus, NotificationEvent,
    NotificationItem, NotificationPreferences,
)
from .telegram import TelegramResult
from .test_events import activate
from .test_fixtures import DeliveryTransport


HOST = "inbox.private.example"
CHAT = 761298341
TOKEN = "123456:fictional_delivery"


@override_settings(
    TELEGRAM_ALLOWED_HOST=HOST, TELEGRAM_PRIVATE_ORIGIN=f"https://{HOST}",
    TELEGRAM_REAL_ENABLED=True, TELEGRAM_SENDER=True, TELEGRAM_TOKEN_FILE=None,
)
class DeliveryTests(TransactionTestCase):
    participate = test_budget_races.BudgetRaceTests.participate
    wait_for_blockers = test_budget_races.BudgetRaceTests.wait_for_blockers
    collect = test_budget_races.BudgetRaceTests.collect

    def setUp(self):
        scenario = create_inbox_scenario()
        self.preferences = activate(NotificationPreferences(), CHAT)
        self.event = NotificationItem.record(
            preferences=self.preferences, assessment=scenario.h17_v2, alert=True,
        ).alert
        self.token = self.enterContext(patch("notifications.config._read_token", return_value=TOKEN))
        self.transport = DeliveryTransport()
        self.observer = psycopg.connect(**connection.get_connection_params(), autocommit=True)
        self.addCleanup(self.observer.close)
        self.observer.execute("SET statement_timeout = '2s'")
        self.observer_pid = self.observer.info.backend_pid

    def deliver(self):
        return deliver_event(event_id=self.event.pk, transport=self.transport)

    def observed_attempts(self, *, lock=False):
        # NOWAIT also proves that the sender released all three row locks.
        query = """
            SELECT e.status, a.number, a.result, a.possible_send_at IS NOT NULL,
                   a.finished_at IS NOT NULL, a.error_code, a.message_id
            FROM notifications_notificationevent e
            JOIN notifications_deliveryattempt a ON a.event_id = e.id
            JOIN notifications_notificationpreferences p ON p.scope = e.scope_id
            WHERE e.id = %s ORDER BY a.number
        """
        if lock:
            query += " FOR UPDATE OF e, a, p NOWAIT"
        return self.observer.execute(query, [self.event.pk]).fetchall()

    def assert_unclaimed(self):
        self.event.refresh_from_db()
        self.assertEqual(self.event.status, DeliveryStatus.PENDING)
        self.assertEqual(self.observed_attempts(), [])
        self.assertEqual(self.transport.attempts, 0)

    def test_receipt_and_committed_marker_before_the_only_request(self):
        calls = []
        expected = NotificationMessage(self.event).send_parameters()

        def respond(request):
            calls.append((
                connection.in_atomic_block, transaction.get_autocommit(),
                connection.connection.info.backend_pid != self.observer_pid,
                self.observed_attempts(lock=True),
                json.loads(request.content) == {"chat_id": CHAT, **expected},
            ))
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 17}})

        self.transport = httpx.MockTransport(respond)
        with self.assertNoLogs("httpx", level="DEBUG"):
            self.assertEqual(self.deliver(), DeliveryStatus.SENT)
            self.assertIsNone(self.deliver())
        self.assertEqual(calls, [(False, True, True, [("sending", 1, "active", True, False, "", None)], True)])
        self.assertEqual(self.observed_attempts(), [("sent", 1, "accepted", True, True, "", 17)])
        attempt = self.event.attempts.get()
        self.assertLessEqual(self.event.created_at, attempt.started_at)
        self.assertLessEqual(attempt.started_at, attempt.possible_send_at)
        self.assertLessEqual(attempt.possible_send_at, attempt.finished_at)
        for instant in (attempt.started_at, attempt.possible_send_at, attempt.finished_at):
            self.assertIs(instant.tzinfo, UTC)
        self.token.assert_called_once_with()

    def test_two_workers_contend_for_the_event_and_only_one_submits(self):
        barrier, pids = Barrier(3, timeout=10), [None, None]
        submitted, release = Event(), Event()
        requests = []

        def respond(request):
            requests.append(connection.connection.info.backend_pid)
            submitted.set()
            if not release.wait(timeout=10):
                raise TimeoutError("The test did not release the response.")
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 17}})

        def worker(index):
            return deliver_event(event_id=self.event.pk, transport=httpx.MockTransport(respond))

        with ThreadPoolExecutor(max_workers=2) as pool:
            try:
                with transaction.atomic():
                    NotificationEvent.objects.select_for_update().get(pk=self.event.pk)
                    blocker = connection.connection.info.backend_pid
                    futures = [pool.submit(self.participate, i, barrier, pids, worker) for i in range(2)]
                    barrier.wait()
                    self.wait_for_blockers(pids, blocker)
                    self.assertEqual(self.observed_attempts(), [])
                self.assertTrue(submitted.wait(timeout=5))
                # The losing worker must finish even while Telegram is waiting.
                done, pending = wait(futures, timeout=5, return_when=FIRST_COMPLETED)
                self.assertEqual((len(done), len(pending)), (1, 1))
                self.assertEqual(done.pop().result(), (None, None))
                self.assertEqual(self.observed_attempts(lock=True), [
                    ("sending", 1, "active", True, False, "", None),
                ])
            finally:
                release.set()
            outcomes = self.collect(futures, pids)
        self.assertCountEqual(outcomes, [(DeliveryStatus.SENT, None), (None, None)])
        self.assertEqual(requests, [pids[outcomes.index((DeliveryStatus.SENT, None))]])
        self.assertEqual(self.observed_attempts(), [("sent", 1, "accepted", True, True, "", 17)])
        self.token.assert_called_once_with()

    def test_disabled_sender_and_disabled_preferences_never_read_token(self):
        for settings in ({"TELEGRAM_REAL_ENABLED": False}, {"TELEGRAM_SENDER": False}):
            with self.settings(**settings):
                self.assertIsNone(self.deliver())
        self.preferences.enabled = False
        self.preferences.save()
        self.assertIsNone(self.deliver())
        self.token.assert_not_called()
        self.assert_unclaimed()

    def test_changed_and_reconfirmed_destination_cannot_receive_an_old_alert(self):
        for chat in (CHAT + 1, CHAT):
            activate(self.preferences, chat)
            self.assertNotEqual(self.preferences.confirmed_recipient, self.event.recipient)
            self.assertIsNone(self.deliver())
            self.assert_unclaimed()
        self.token.assert_not_called()

    def test_change_at_marker_commit_stops_the_request_without_redirecting(self):
        save = DeliveryAttempt.save

        def change_on_commit(attempt, *args, **kwargs):
            save(attempt, *args, **kwargs)
            if attempt.possible_send_at and not attempt.finished_at:
                transaction.on_commit(lambda: activate(self.preferences, CHAT + 1))

        with patch.object(DeliveryAttempt, "save", change_on_commit):
            self.assertEqual(self.deliver(), DeliveryStatus.UNCERTAIN)
        self.assertNotEqual(self.preferences.confirmed_recipient, self.event.recipient)
        self.assertIsNone(self.deliver())
        self.assertEqual(self.transport.attempts, 0)
        self.assertEqual(self.observed_attempts(), [
            ("uncertain", 1, "uncertain", True, True, "interrupted", None),
        ])

    def test_missing_configuration_and_implicit_transport_fail_before_claim(self):
        with self.assertRaises(ValueError):
            deliver_event(event_id=self.event.pk, transport=None)
        for invalid in (True, str(self.event.pk), 0):
            with self.assertRaises(ValueError):
                deliver_event(event_id=invalid, transport=self.transport)
        with self.settings(TELEGRAM_PRIVATE_ORIGIN="https://other.example"):
            with self.assertRaises(ImproperlyConfigured):
                self.deliver()
        self.token.assert_not_called()
        self.assert_unclaimed()

    def test_outer_transaction_cannot_hide_a_submission_or_undo_its_marker(self):
        with transaction.atomic(), self.assertRaisesMessage(ValueError, "autocommit"):
            self.deliver()
        self.token.assert_not_called()
        self.assert_unclaimed()

    def test_rollback_after_writing_the_marker_prevents_transport(self):
        save = DeliveryAttempt.save

        def rollback_after_marker(attempt, *args, **kwargs):
            save(attempt, *args, **kwargs)
            if attempt.possible_send_at is not None:
                self.assertTrue(self.event.attempts.filter(possible_send_at__isnull=False).exists())
                self.assertEqual(NotificationEvent.objects.get(pk=self.event.pk).status, DeliveryStatus.SENDING)
                self.assertEqual(self.observed_attempts(), [])
                raise test_budget_races.ForcedRollback("Fictional marker rollback")

        with patch.object(DeliveryAttempt, "save", rollback_after_marker):
            with self.assertRaises(test_budget_races.ForcedRollback):
                self.deliver()
        self.assert_unclaimed()
        self.assertEqual(self.deliver(), DeliveryStatus.SENT)
        self.assertEqual(self.transport.attempts, 1)

    def test_definitive_rejection_is_sanitized_and_final(self):
        calls = []

        def reject(request):
            calls.append(1)
            return httpx.Response(403, json={"ok": False, "description": f"{request.url} {request.content!r}"})

        self.transport = httpx.MockTransport(reject)
        with self.assertNoLogs("httpx", level="DEBUG"), self.assertNoLogs("notifications", level="DEBUG"):
            self.assertEqual(self.deliver(), DeliveryStatus.FAILED)
            self.assertIsNone(self.deliver())
        self.assertEqual(calls, [1])
        self.assertEqual(self.observed_attempts(), [("failed", 1, "rejected", True, True, "rejected", None)])
        self.assertIsNone(self.event.attempts.get().next_retry_at)

    def test_a17_lost_response_stays_uncertain_across_replays(self):
        self.transport.lose_next_response = True
        self.assertEqual(self.deliver(), DeliveryStatus.UNCERTAIN)
        for _ in range(3):
            self.assertIsNone(self.deliver())
        self.assertEqual(self.transport.attempts, 1)
        self.assertEqual(self.observed_attempts(), [("uncertain", 1, "uncertain", True, True, "timeout", None)])
        self.assertIsNone(self.event.attempts.get().next_retry_at)
        self.token.assert_called_once_with()

    def test_success_without_a_valid_receipt_does_not_authorize_another_attempt(self):
        self.transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"ok": True, "result": {}}))
        self.assertEqual(self.deliver(), DeliveryStatus.UNCERTAIN)
        self.assertIsNone(self.deliver())
        self.assertEqual(self.observed_attempts(), [
            ("uncertain", 1, "uncertain", True, True, "invalid_response", None),
        ])

    def test_client_cleanup_failure_cannot_erase_a_receipt_or_leak_details(self):
        with patch.object(self.transport, "close", side_effect=RuntimeError(TOKEN)) as close:
            with self.assertNoLogs("notifications", level="DEBUG"):
                self.assertEqual(self.deliver(), DeliveryStatus.SENT)
            close.assert_called_once()
        self.assertEqual(self.observed_attempts(), [("sent", 1, "accepted", True, True, "", 1)])

    def test_only_a_due_attempt_can_start_and_a_prior_id_cannot_settle_it(self):
        # A pre-existing schedule, not a retry policy in the delivery function.
        start = timezone.now() - timedelta(minutes=5)
        NotificationEvent.objects.filter(pk=self.event.pk).update(created_at=start)
        first = DeliveryAttempt.objects.create(
            event=self.event, number=1, started_at=start, possible_send_at=start,
        )
        first.result = DeliveryResult.REJECTED
        first.error_code = DeliveryError.RATE_LIMITED
        first.finished_at = start + timedelta(seconds=1)
        first.next_retry_at = start + timedelta(minutes=1)
        first.save()
        self.event.status = DeliveryStatus.RETRY_WAIT
        self.event.save(update_fields=["status"])
        with patch("notifications.delivery.timezone.now", return_value=first.finished_at):
            self.assertIsNone(self.deliver())
        self.assertEqual(self.transport.attempts, 0)
        self.token.assert_not_called()

        late = []

        def respond(request):
            late.append(_settle(self.event.pk, first.pk, TelegramResult(DeliveryResult.ACCEPTED, message_id=99)))
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 17}})

        self.transport = httpx.MockTransport(respond)
        self.assertEqual(self.deliver(), DeliveryStatus.SENT)
        self.assertEqual(late, [None])
        self.assertEqual(self.observed_attempts(), [
            ("sent", 1, "rejected", True, True, "rate_limited", None),
            ("sent", 2, "accepted", True, True, "", 17),
        ])

    def test_late_receipt_cannot_replace_an_independent_decision(self):
        def interrupt():
            try:
                with transaction.atomic():
                    event = NotificationEvent.objects.select_for_update(nowait=True).get(pk=self.event.pk)
                    attempt = event.attempts.select_for_update(nowait=True).get()
                    attempt.result = DeliveryResult.UNCERTAIN
                    attempt.error_code = DeliveryError.INTERRUPTED
                    attempt.finished_at = timezone.now()
                    attempt.save()
                    event.status = DeliveryStatus.UNCERTAIN
                    event.save(update_fields=["status"])
                    return connection.connection.info.backend_pid
            finally:
                connections.close_all()

        decisions = []

        def respond(request):
            with ThreadPoolExecutor(max_workers=1) as pool:
                decisions.append(pool.submit(interrupt).result(timeout=5))
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 17}})

        self.transport = httpx.MockTransport(respond)
        self.assertIsNone(self.deliver())
        self.assertIsNone(self.deliver())
        self.assertEqual(len(decisions), 1)
        self.assertNotEqual(decisions[0], connection.connection.info.backend_pid)
        self.assertEqual(self.observed_attempts(), [
            ("uncertain", 1, "uncertain", True, True, "interrupted", None),
        ])

    def test_settlement_rollback_keeps_the_committed_marker_and_blocks_replay(self):
        save = NotificationEvent.save

        def fail_after_receipt(event, *args, **kwargs):
            save(event, *args, **kwargs)
            if event.status == DeliveryStatus.SENT:
                self.assertEqual(event.attempts.get().message_id, 1)
                raise test_budget_races.ForcedRollback("Fictional settlement rollback")

        with patch.object(NotificationEvent, "save", fail_after_receipt):
            with self.assertRaises(test_budget_races.ForcedRollback):
                self.deliver()
        self.assertEqual(self.observed_attempts(), [("sending", 1, "active", True, False, "", None)])
        self.assertIsNone(self.deliver())
        self.assertEqual(self.transport.attempts, 1)
