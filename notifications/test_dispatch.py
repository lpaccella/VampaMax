"""PostgreSQL dispatch, periodic startup and worker tests with fictional inputs."""

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from time import monotonic, sleep
from unittest.mock import patch
from uuid import uuid4

import psycopg
from asgiref.sync import async_to_sync
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.db import connection, transaction
from django.test import TransactionTestCase, override_settings
from procrastinate.contrib.django import app
from procrastinate.contrib.django.models import ProcrastinateJob
from procrastinate.exceptions import ConnectorException
from procrastinate.periodic import PeriodicDeferrer

from analysis import test_budget_races
from analysis.models import AnalysisAttempt, AnalysisJob, BudgetExhaustionEvent, IncrementalVersion
from inbox.test_fixtures import ScenarioClock, create_inbox_scenario
from jobs.testing import clean_created_queue_rows_after_test

from .dispatch import dispatch_notifications
from .events import record_assessment, record_budget_exhaustion
from .models import (
    DeliveryAttempt, DeliveryStatus, EventKind, NotificationEvent, NotificationItem,
    NotificationPreferences, SummaryMember,
)
from .tasks import deliver_notification, notification_tick
from .test_events import CUTOFF, activate
from .test_fixtures import DeliveryTransport


DAY = timedelta(days=1)


@override_settings(
    TELEGRAM_SENDER=True, TELEGRAM_REAL_ENABLED=True, TELEGRAM_TOKEN_FILE=None,
    TELEGRAM_ALLOWED_HOST="inbox.private.example", TELEGRAM_PRIVATE_ORIGIN="https://inbox.private.example",
    INVENTORY_REAL_ENABLED=False,
)
class DispatchTests(TransactionTestCase):
    participate = test_budget_races.BudgetRaceTests.participate
    wait_for_blockers = test_budget_races.BudgetRaceTests.wait_for_blockers
    collect = test_budget_races.BudgetRaceTests.collect

    def setUp(self):
        clean_created_queue_rows_after_test(self)
        self.scenario = create_inbox_scenario()
        self.preferences = activate(NotificationPreferences())
        self.observer = psycopg.connect(**connection.get_connection_params(), autocommit=True)
        self.addCleanup(self.observer.close)
        self.observer_pid = self.observer.info.backend_pid
        self.observer.execute("SET statement_timeout = '2s'")
        self.transport = DeliveryTransport()
        self.factory = self.enterContext(patch("notifications.tasks.httpx.HTTPTransport", return_value=self.transport))
        self.token = self.enterContext(patch("notifications.config._read_token", return_value="123:fictional_dispatch"))

    @property
    def jobs(self):
        return ProcrastinateJob.objects.filter(task_name=deliver_notification.name).order_by("pk")

    def record(self, assessment):
        version = IncrementalVersion.objects.get(observation=assessment.observation, incremental=True)
        job, _ = AnalysisJob.objects.get_or_create(incremental_version=version)
        attempt, _ = AnalysisAttempt.objects.get_or_create(job=job, number=1, defaults={"request_id": uuid4()})
        return record_assessment(assessment=assessment, attempt=attempt)

    def observed(self):
        return self.observer.execute("""
            SELECT (SELECT count(*) FROM notifications_notificationevent),
                   (SELECT count(*) FROM notifications_summarymember),
                   (SELECT count(*) FROM procrastinate_jobs WHERE task_name = %s)
        """, [deliver_notification.name]).fetchone()

    def assert_queue(self, *events):
        self.assertEqual(list(self.jobs.values_list("queue_name", "status", "args", "queueing_lock")), [
            ("notifications", "todo", {"event_id": event.pk}, f"notifications.event:{event.pk}")
            for event in events
        ])
        for job in self.jobs:
            self.assertIs(type(job.args["event_id"]), int)

    def test_immediate_alert_and_budget_commit_with_identifier_only_jobs(self):
        with transaction.atomic():
            item = self.record(self.scenario.h17_v2)
            self.assertEqual(self.record(self.scenario.h17_v2), item)
            self.record(self.scenario.h18)
            self.assert_queue(item.alert)
            episode = BudgetExhaustionEvent.objects.create(period=self.scenario.period)
            notice = record_budget_exhaustion(exhaustion=episode)
            self.assertEqual(record_budget_exhaustion(exhaustion=episode), notice)
            self.assert_queue(item.alert, notice)
            self.assertEqual(self.observed(), (0, 0, 0))
        self.assertEqual(self.observed(), (2, 0, 2))
        self.assertEqual((item.alert.kind, notice.kind), (EventKind.ALERT, EventKind.BUDGET))
        self.token.assert_not_called()
        self.factory.assert_not_called()

    def test_outer_rollback_removes_alert_item_and_job(self):
        with self.assertRaisesRegex(RuntimeError, "Rollback"), transaction.atomic():
            item = self.record(self.scenario.h17_v2)
            self.assert_queue(item.alert)
            raise RuntimeError("Rollback")
        self.assertEqual(self.observed(), (0, 0, 0))
        self.assertFalse(NotificationItem.objects.exists())

    def test_database_rejection_rolls_back_summary_members_and_job(self):
        item = self.record(self.scenario.h18)
        clock = ScenarioClock(CUTOFF)
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("ALTER TABLE procrastinate_jobs ADD CONSTRAINT reject_notification "
                               "CHECK (task_name <> 'notifications.deliver_notification') NOT VALID")
            with self.assertRaises(ConnectorException):
                dispatch_notifications(clock=clock)
            self.assertFalse(SummaryMember.objects.exists())
            self.assertFalse(NotificationEvent.objects.exists())
            transaction.set_rollback(True)
        self.assertEqual(self.observed(), (0, 0, 0))
        with transaction.atomic():
            dispatch_notifications(clock=clock)
            self.assert_queue(item.summary_member.summary)
            self.assertEqual(self.observed(), (0, 0, 0))
        self.assertEqual(self.observed(), (1, 1, 1))

    @override_settings(PROCRASTINATE_DATABASE_ALIAS="another")
    def test_split_alias_fails_before_commit(self):
        with self.assertRaises(ImproperlyConfigured):
            self.record(self.scenario.h17_v2)
        self.assertEqual(self.observed(), (0, 0, 0))
        self.assertFalse(NotificationItem.objects.exists())

    def test_first_periodic_tick_recovers_pending_and_overdue_days_in_order(self):
        with self.settings(TELEGRAM_REAL_ENABLED=False):
            high = self.record(self.scenario.h17_v2)
            self.record(self.scenario.h18)
            old = NotificationItem.record(
                preferences=self.preferences, assessment=self.scenario.h17_v1, alert=False,
            )
            self.assert_queue()
        now = CUTOFF + 3 * DAY
        latest = int(now.timestamp())
        deferrer = PeriodicDeferrer(app.periodic_registry)
        ticks = [(entry.task, stamp) for entry, stamp in deferrer.get_previous_tasks(at=latest + 0.5)
                 if entry.task.name == notification_tick.name]
        self.assertEqual(ticks, [(notification_tick, latest)])
        self.assertEqual(notification_tick.queue, "maintenance")
        with patch("notifications.tasks.timezone.now", return_value=now):
            task, timestamp = ticks[0]
            task(timestamp=timestamp)
            self.assertEqual(self.observed(), (3, 3, 3))
            notification_tick(timestamp=latest)
        first, second = NotificationEvent.objects.filter(kind=EventKind.SUMMARY).order_by("pk")
        self.assertEqual((first.cutoff_at, second.cutoff_at), (CUTOFF - DAY, CUTOFF))
        self.assertEqual(first.members.get().item, old)
        self.assertEqual(second.members.count(), 2)
        self.assert_queue(high.alert, first, second)
        self.assertFalse(DeliveryAttempt.objects.exists())

    def test_fresh_worker_discovers_and_dispatches_without_a_manual_tick(self):
        with self.settings(TELEGRAM_SENDER=False):
            high = self.record(self.scenario.h17_v2)
            medium = self.record(self.scenario.h18)
        self.assertEqual(self.observed(), (1, 0, 0))
        # A fresh interpreter has no imported test tasks or in-memory cutoff.
        # Keep delivery on its own queue so the parent can inspect the committed
        # jobs before running them with its counting transport.
        code = """
import django
from datetime import UTC, datetime
from unittest.mock import patch
django.setup()
from django.core.management import call_command
from django.test import override_settings
from procrastinate.contrib.django import app

assert "notifications.notification_tick" in app.tasks
assert "notifications.deliver_notification" in app.tasks
with (
    patch("httpx.HTTPTransport.handle_request", side_effect=AssertionError("Offline")),
    patch("notifications.tasks.timezone") as clock,
    override_settings(TELEGRAM_SENDER=True, TELEGRAM_REAL_ENABLED=True, TELEGRAM_TOKEN_FILE=None),
):
    clock.now.return_value = datetime(2026, 12, 23, 17, tzinfo=UTC)
    call_command("procrastinate", "worker", "--queues=maintenance", "--concurrency=1")
"""
        environment = {
            key: os.environ[key] for key in (
                "DJANGO_SECRET_KEY_FILE", "POSTGRES_PASSWORD_FILE", "CREDENTIALS_MASTER_KEY_FILE",
            )
        }
        environment.update(
            DJANGO_SETTINGS_MODULE="vampamax.settings",
            POSTGRES_DB=connection.settings_dict["NAME"],
            POSTGRES_USER=connection.settings_dict["USER"],
            POSTGRES_HOST=connection.settings_dict["HOST"],
            # Other tests can already have deferred this minute's periodic job.
            VAMPAMAX_JOB_RECOVERY_INTERVAL_SECONDS="2",
        )
        ticks = ProcrastinateJob.objects.filter(task_name=notification_tick.name).order_by("pk")
        previous = list(ticks.values_list("pk", flat=True))
        with subprocess.Popen(
            [sys.executable, "-B", "-c", code], env=environment,
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
        ) as worker:
            try:
                deadline = monotonic() + 15
                while monotonic() < deadline:
                    if worker.poll() is not None:
                        self.fail(worker.stderr.read())
                    first = ticks.exclude(pk__in=previous).first()
                    if first and first.status not in ("todo", "doing"):
                        self.assertEqual(first.status, "succeeded")
                        self.assertEqual(set(first.args), {"timestamp"})
                        break
                    sleep(0.05)
                else:
                    self.fail("No completed notification tick during worker startup.")
            finally:
                if worker.poll() is None:
                    worker.terminate()
                    try:
                        worker.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        worker.kill()
                        worker.wait()
                        self.fail("The maintenance worker did not stop gracefully.")
        self.assertEqual(self.observed(), (2, 2, 2))
        summary = NotificationEvent.objects.get(kind=EventKind.SUMMARY)
        self.assertEqual(summary.cutoff_at, CUTOFF)
        self.assertCountEqual(summary.members.values_list("item_id", flat=True), [high.pk, medium.pk])
        self.assert_queue(high.alert, summary)
        self.assertFalse(DeliveryAttempt.objects.exists())
        call_command("procrastinate", "worker", "--one-shot", "--queues=notifications")
        self.assertEqual(self.transport.attempts, 2)
        self.assertEqual(DeliveryAttempt.objects.filter(message_id__isnull=False).count(), 2)

    def test_quiet_day_and_late_item_in_the_same_worker(self):
        clock = ScenarioClock(CUTOFF)
        dispatch_notifications(clock=clock)
        self.record(self.scenario.h18)
        dispatch_notifications(clock=clock)
        self.assertEqual(self.observed(), (0, 0, 0))
        clock.advance(DAY)
        dispatch_notifications(clock=clock)
        summary = NotificationEvent.objects.get()
        self.assertEqual(summary.cutoff_at, CUTOFF + DAY)
        self.assert_queue(summary)

    def test_disabled_sender_freezes_summary_and_startup_preserves_its_members(self):
        clock = ScenarioClock(CUTOFF)
        with self.settings(TELEGRAM_SENDER=False):
            high = self.record(self.scenario.h17_v2)
            dispatch_notifications(clock=clock)
            frozen = NotificationEvent.objects.get(kind=EventKind.SUMMARY)
            self.assert_queue()
        late = self.record(self.scenario.h18)
        with patch("notifications.dispatch._last_cutoff", None):
            dispatch_notifications(clock=clock)
            self.assert_queue(high.alert, frozen)
            clock.advance(DAY)
            dispatch_notifications(clock=clock)
        self.assertEqual(frozen.members.get().item, high)
        following = late.summary_member.summary
        self.assertEqual(following.cutoff_at, CUTOFF + DAY)
        self.assert_queue(high.alert, frozen, following)

    def test_two_ticks_contend_and_enqueue_each_event_once(self):
        with self.settings(TELEGRAM_SENDER=False):
            high = self.record(self.scenario.h17_v2)
            self.assert_queue()
        barrier, pids = Barrier(3, timeout=10), [None, None]
        with patch("notifications.tasks.timezone.now", return_value=CUTOFF), ThreadPoolExecutor(2) as pool:
            with transaction.atomic():
                NotificationPreferences.objects.select_for_update().get()
                blocker = connection.connection.info.backend_pid
                futures = [pool.submit(self.participate, i, barrier, pids,
                                       lambda _: notification_tick(timestamp=0)) for i in range(2)]
                barrier.wait()
                self.wait_for_blockers(pids, blocker)
            self.assertEqual(self.collect(futures, pids), [(None, None), (None, None)])
        self.assertEqual(self.observed(), (2, 1, 2))
        self.assert_queue(high.alert, high.summary_member.summary)

    def test_worker_and_replay_use_one_fake_request_per_event(self):
        high = self.record(self.scenario.h17_v2)
        dispatch_notifications(clock=ScenarioClock(CUTOFF))
        summary = high.summary_member.summary
        self.assert_queue(high.alert, summary)
        with self.assertNoLogs("httpx", level="DEBUG"):
            call_command("procrastinate", "worker", "--one-shot", "--queues=notifications")
            self.assertEqual(self.transport.attempts, 2)
            for job in self.jobs:
                self.assertEqual(job.status, "succeeded")
                deliver_notification(**job.args)
        dispatch_notifications(clock=ScenarioClock(CUTOFF + DAY))
        self.assertEqual(self.jobs.count(), 2)
        self.assertEqual(NotificationEvent.objects.filter(status=DeliveryStatus.SENT).count(), 2)
        self.assertEqual(DeliveryAttempt.objects.filter(message_id__isnull=False).count(), 2)
        self.assertEqual(self.transport.attempts, 2)
        self.assertEqual(self.factory.call_count, 2)
        self.factory.assert_called_with(retries=0, trust_env=False)

    def test_budget_only_day_and_uncertain_delivery_stay_quiet_on_replay(self):
        with self.settings(TELEGRAM_REAL_ENABLED=False):
            event = record_budget_exhaustion(
                exhaustion=BudgetExhaustionEvent.objects.create(period=self.scenario.period),
            )
            dispatch_notifications(clock=ScenarioClock(CUTOFF))
            self.assert_queue()
        dispatch_notifications(clock=ScenarioClock(CUTOFF))
        self.assert_queue(event)
        self.transport.lose_next_response = True
        call_command("procrastinate", "worker", "--one-shot", "--queues=notifications")
        self.assertEqual(self.jobs.get().status, "succeeded")
        deliver_notification(event_id=event.pk)
        dispatch_notifications(clock=ScenarioClock(CUTOFF + DAY))
        self.assertEqual(NotificationEvent.objects.get().status, DeliveryStatus.UNCERTAIN)
        self.assertEqual(self.jobs.count(), 1)
        self.assertEqual(self.transport.attempts, 1)
        self.assertIsNone(event.attempts.get().message_id)

    def test_disabled_incomplete_and_replaced_sender_never_open_transport(self):
        event = self.record(self.scenario.h17_v2).alert
        for changes in ({"TELEGRAM_REAL_ENABLED": False}, {"TELEGRAM_SENDER": False}):
            with self.settings(**changes):
                deliver_notification(event_id=event.pk)
        with self.settings(TELEGRAM_PRIVATE_ORIGIN=""), self.assertRaises(ImproperlyConfigured):
            deliver_notification(event_id=event.pk)
        activate(self.preferences, chat_id=873214965)
        deliver_notification(event_id=event.pk)
        dispatch_notifications(clock=ScenarioClock(CUTOFF))
        self.token.assert_not_called()
        self.factory.assert_not_called()
        self.assertFalse(DeliveryAttempt.objects.exists())
        self.assertEqual(NotificationEvent.objects.get().status, DeliveryStatus.PENDING)

    def test_live_job_is_not_queued_again_but_unclaimed_work_survives_worker_loss(self):
        event = self.record(self.scenario.h17_v2).alert
        manager = app.job_manager
        worker = async_to_sync(manager.register_worker)()
        try:
            job = async_to_sync(manager.fetch_job)(queues=["notifications"], worker_id=worker)
            self.assertEqual(job.id, self.jobs.get().pk)
            dispatch_notifications(clock=self.scenario.clock)
            self.assertEqual(self.jobs.get().status, "doing")
        finally:
            async_to_sync(manager.unregister_worker)(worker)
        dispatch_notifications(clock=self.scenario.clock)
        dispatch_notifications(clock=self.scenario.clock)
        self.assertEqual(self.jobs.get(status="todo").args, {"event_id": event.pk})
        self.assertFalse(DeliveryAttempt.objects.exists())
