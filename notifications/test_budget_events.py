"""A14 and A15 with PostgreSQL, fictional inventory and no notification transport."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.db import connection, transaction
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from procrastinate.contrib.django.models import ProcrastinateJob

from analysis import test_budget_races, test_resume
from analysis.budget import reserve, settle
from analysis.models import BudgetExhaustionEvent, LedgerAttempt, MonthlyBudget, PendingReservation
from analysis.periods import increase_current_limit, open_period
from companies.models import Company, CompanyQuery, Source
from inventory.connectors.contracts import PageCoverage, PageResult
from inventory.services import process_search_page
from inventory.tasks import monitor_tick, run_search_page
from jobs.testing import clean_created_queue_rows_after_test

from .models import (
    DeliveryAttempt, DeliveryStatus, EventKind, NotificationEvent, NotificationItem, NotificationPreferences,
)
from .test_events import activate


@override_settings(INVENTORY_REAL_ENABLED=False, TELEGRAM_REAL_ENABLED=False, TELEGRAM_SENDER=False)
class BudgetEventTests(TransactionTestCase):
    # Share the independent PostgreSQL sessions and lock observer with the ledger tests.
    setUp = test_budget_races.BudgetRaceTests.setUp
    reserve_work = test_budget_races.BudgetRaceTests.reserve_work
    participate = test_budget_races.BudgetRaceTests.participate
    wait_for_blockers = test_budget_races.BudgetRaceTests.wait_for_blockers
    collect = test_budget_races.BudgetRaceTests.collect

    def test_a14_two_reservations_one_notice_and_a_quiet_monitor_cycle(self):
        clean_created_queue_rows_after_test(self)
        preferences = activate(NotificationPreferences())
        due = timezone.now().replace(microsecond=0)
        Company.objects.filter(pk=self.company.pk).update(
            monitor_active=True, monitor_next_due_at=due, monitor_anchor_day=due.day,
            monitor_anchor_time=due.time(), time_zone="UTC",
            monitoring_interval=Company.MonitoringInterval.TWENTY_FOUR_HOURS,
        )
        source = self.company.sources.create(source=Source.GRAYHATWARFARE, enabled=True)
        source.queries.create(kind=CompanyQuery.Kind.LITERAL, original_text="fictional", enabled=True)
        queued = set(ProcrastinateJob.objects.values_list("pk", flat=True))

        barrier, pids = Barrier(3, timeout=10), [None, None]
        with ThreadPoolExecutor(max_workers=2) as pool:
            with transaction.atomic():
                MonthlyBudget.objects.select_for_update().get()
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    blocker = cursor.fetchone()[0]
                futures = [pool.submit(self.participate, i, barrier, pids, self.reserve_work)
                           for i in range(2)]
                barrier.wait()
                self.wait_for_blockers(pids, blocker)
            outcomes = self.collect(futures, pids)
        self.assertEqual([error for _, error in outcomes], [None, None])
        self.assertCountEqual([result.status for result, _ in outcomes], ["admitted", "pending"])
        self.assertEqual(self.period.ledger_totals().reserved_usd, 7)
        wait = PendingReservation.objects.get()
        self.assertEqual(wait.amounts_usd, {"ai": "7.000000"})
        notice = NotificationEvent.objects.get()
        self.assertEqual((notice.kind, notice.status), (EventKind.BUDGET, DeliveryStatus.PENDING))
        self.assertEqual((notice.exhaustion, notice.recipient), (wait.event, preferences.confirmed_recipient))
        self.assertEqual(notice.created_at.utcoffset(), timedelta(0))

        settle(attempt_id=LedgerAttempt.objects.get().pk, outcome="billed", amounts_usd={"ai": Decimal(6)})
        for _ in range(3):
            result = self.reserve_work(self.work_ids.index(wait.work_id))
            self.assertEqual((result.status, result.available_usd), ("pending", 4))
        self.assertSetEqual(set(ProcrastinateJob.objects.values_list("pk", flat=True)), queued)

        monitor_tick(timestamp=int(due.timestamp()))
        run = self.company.monitor_cycles.get(due_at=due).participations.get().search_run
        job = ProcrastinateJob.objects.exclude(pk__in=queued).get(task_name=run_search_page.name)
        process_search_page(
            **job.args, read_page=lambda request: PageResult(request=request, coverage=PageCoverage.EMPTY),
        )
        run.refresh_from_db()
        self.company.refresh_from_db()
        self.assertEqual((run.status, run.coverage), ("completed", "empty"))
        self.assertTrue(self.company.monitor_active)
        self.assertEqual(self.company.monitor_next_due_at, due + timedelta(days=1))
        self.assertEqual((self.period.ledger_totals().consumed_usd, self.period.available_usd()), (6, 4))
        pending = PendingReservation.objects.get()
        episode = BudgetExhaustionEvent.objects.get()
        self.assertEqual((pending.pk, pending.event_id, pending.resolved_at), (wait.pk, episode.pk, None))
        self.assertEqual((episode.pk, episode.resolved_at), (notice.exhaustion_id, None))
        self.assertEqual(NotificationEvent.objects.get(), notice)
        self.assertFalse(NotificationItem.objects.exists())
        self.assertFalse(DeliveryAttempt.objects.exists())

    def test_notification_failure_rolls_back_the_wait_episode_and_notice(self):
        activate(NotificationPreferences())
        self.reserve_work(0)
        record = NotificationEvent.record_budget

        def fail_after_insert(**kwargs):
            notice = record(**kwargs)
            self.assertEqual(PendingReservation.objects.get().event, notice.exhaustion)
            self.assertEqual(NotificationEvent.objects.get(), notice)
            raise RuntimeError("Fictional failure after insert")

        with patch.object(NotificationEvent, "record_budget", side_effect=fail_after_insert):
            with self.assertRaisesRegex(RuntimeError, "Fictional failure"):
                self.reserve_work(1)
        self.assertFalse(PendingReservation.objects.exists())
        self.assertFalse(BudgetExhaustionEvent.objects.exists())
        self.assertFalse(NotificationEvent.objects.exists())
        self.assertEqual(self.period.available_usd(), 3)
        self.assertEqual(self.reserve_work(1).status, "pending")
        self.assertEqual(NotificationEvent.objects.get().exhaustion, PendingReservation.objects.get().event)

    def test_shared_episode_closes_only_after_last_wait_then_allows_a_new_notice(self):
        preferences = activate(NotificationPreferences())
        first = self.reserve_work(0)
        self.reserve_work(1)
        original = NotificationEvent.objects.get()
        other = Company.objects.create(name="Fictional Meadow")
        terms = dict(period_id=self.period.pk, company_id=other.pk, work_id=uuid4(),
                     attempt_number=1, amounts_usd={"ai": Decimal(7)})
        self.assertEqual(reserve(**terms).status, "pending")
        self.assertEqual(original.exhaustion.waiting_work.count(), 2)
        settle(attempt_id=first.attempt_id, outcome="not_sent")
        second = self.reserve_work(1)
        self.assertEqual(second.status, "admitted")
        self.assertEqual(reserve(**terms).status, "pending")
        self.assertEqual(BudgetExhaustionEvent.objects.get(resolved_at=None), original.exhaustion)
        self.assertEqual(NotificationEvent.objects.get(), original)

        settle(attempt_id=second.attempt_id, outcome="not_sent")
        self.assertEqual(reserve(**terms).status, "admitted")
        original.exhaustion.refresh_from_db()
        self.assertIsNotNone(original.exhaustion.resolved_at)
        self.work_ids[0] = uuid4()
        self.assertEqual(self.reserve_work(0).status, "pending")
        current = BudgetExhaustionEvent.objects.get(resolved_at=None)
        self.assertNotEqual(current, original.exhaustion)
        self.assertCountEqual(
            NotificationEvent.objects.filter(recipient=preferences.confirmed_recipient).values_list(
                "exhaustion_id", flat=True,
            ),
            [original.exhaustion_id, current.pk],
        )

    def test_recipient_change_does_not_redirect_or_repeat_an_open_notice(self):
        preferences = activate(NotificationPreferences())
        self.reserve_work(0)
        self.reserve_work(1)
        original = NotificationEvent.objects.get()
        activate(preferences, chat_id=873214965)
        self.assertNotEqual(preferences.confirmed_recipient, original.recipient)
        self.assertEqual(self.reserve_work(1).status, "pending")
        notice = NotificationEvent.objects.get()
        self.assertEqual((notice.pk, notice.recipient), (original.pk, original.recipient))

    def test_disabled_preferences_do_not_backfill_an_episode_on_recheck(self):
        preferences = activate(NotificationPreferences())
        preferences.enabled = False
        preferences.save()
        self.reserve_work(0)
        self.assertEqual(self.reserve_work(1).status, "pending")
        preferences.enabled = True
        preferences.save()
        self.assertEqual(self.reserve_work(1).status, "pending")
        self.assertEqual(PendingReservation.objects.get().event, BudgetExhaustionEvent.objects.get())
        self.assertFalse(NotificationEvent.objects.exists())

    def test_unreadable_destination_does_not_block_the_wait(self):
        activate(NotificationPreferences())
        self.reserve_work(0)
        with self.settings(CREDENTIALS_MASTER_KEY_FILE=None):
            self.assertEqual(self.reserve_work(1).status, "pending")
        self.assertEqual(PendingReservation.objects.get().event, BudgetExhaustionEvent.objects.get())
        self.assertFalse(NotificationEvent.objects.exists())


@override_settings(TELEGRAM_REAL_ENABLED=False, TELEGRAM_SENDER=False)
class BudgetResumeEventTests(TransactionTestCase):
    # Reuse A15's real queue, fictional response and single-charge assertions.
    for _name in ("clean_queue", "configured_query", "reference", "changed", "start_query", "page",
                  "observe", "resource", "price", "context", "attempt", "respond", "finish_queue",
                  "tick", "deliver", "assert_once"):
        locals()[_name] = getattr(test_resume.ResumeTests, _name)
    del _name

    def setUp(self):
        activate(NotificationPreferences())
        test_resume.ResumeTests.setUp(self)
        self.notice = NotificationEvent.objects.get(kind=EventKind.BUDGET)
        self.assertEqual(self.notice.exhaustion, PendingReservation.objects.get().event)

    def assert_resumed_once(self, period, balance):
        self.tick()
        self.tick()
        self.assertEqual(self.deliver().status, "completed")
        self.tick()
        self.assert_once(period, balance)
        self.assertEqual(NotificationEvent.objects.get(kind=EventKind.BUDGET), self.notice)
        self.assertFalse(DeliveryAttempt.objects.exists())

    def test_a15_increase_keeps_one_budget_notice(self):
        period = increase_current_limit(limit_usd=Decimal(13))
        self.assert_resumed_once(period, 0)

    def test_a15_utc_renewal_keeps_one_budget_notice(self):
        following = (timezone.now().replace(day=28) + timedelta(days=4)).replace(
            day=1, hour=0, minute=0, second=0, microsecond=0,
        )
        with patch("django.utils.timezone.now", return_value=following):
            self.assert_resumed_once(open_period(following), 3)
        self.assertEqual(self.old.available_usd(), 4)
