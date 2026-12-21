"""A16 with fictional assessments, a controlled clock and no Telegram transport."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, time, timedelta
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

import psycopg
from django.db import connection, connections, transaction
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from procrastinate.contrib.django.models import ProcrastinateJob

from analysis import test_budget_races
from analysis.models import Assessment, BatchDecision, BatchMember, BudgetExhaustionEvent, InitialBatch
from inbox.test_fixtures import (
    ScenarioClock, create_assessment, create_company_query, create_inbox_scenario, make_reference, record_page,
)

from .digests import InitialBatchBlock, build_due_digests, daily_cutoff, initial_batch_blocks
from .messages import NotificationMessage
from .models import (
    DeliveryAttempt, DeliveryError, DeliveryResult, DeliveryStatus, EventKind, NotificationEvent,
    NotificationItem, NotificationPreferences, SummaryMember,
)
from .test_events import activate


CUTOFF = datetime(2026, 12, 20, 17, tzinfo=UTC)
DAY = timedelta(days=1)
MINUTE = timedelta(minutes=1)


class DailyCutoffTests(SimpleTestCase):
    def test_paris_winter_and_summer(self):
        for month, hour in ((1, 17), (7, 16)):
            self.assertEqual(daily_cutoff(date(2027, month, 20), time(18), "Europe/Paris"),
                             datetime(2027, month, 20, hour, tzinfo=UTC))

    def test_spring_gap_ends_at_first_valid_instant(self):
        self.assertEqual(daily_cutoff(date(2027, 3, 28), time(2, 37, 5, 123), "Europe/Paris"),
                         datetime(2027, 3, 28, 1, tzinfo=UTC))
        self.assertEqual(daily_cutoff(date(2027, 10, 3), time(2, 15), "Australia/Lord_Howe"),
                         datetime(2027, 10, 2, 15, 30, tzinfo=UTC))

    def test_autumn_fold_uses_the_first_occurrence(self):
        self.assertEqual(daily_cutoff(date(2027, 10, 31), time(2, 30), "Europe/Paris"),
                         datetime(2027, 10, 31, 0, 30, tzinfo=UTC))

    def test_schedule_time_must_be_local(self):
        with self.assertRaises(ValueError):
            daily_cutoff(CUTOFF.date(), time(18, tzinfo=UTC), "Europe/Paris")


def record(preferences, assessment, *, alert=False, member=None):
    return NotificationItem.record(
        preferences=preferences, assessment=assessment, alert=alert, batch_member=member,
    )


def finish_alert(item, *, at, accepted):
    # The event field default captured the system clock at import.
    alert = item.alert
    NotificationEvent.objects.filter(pk=alert.pk).update(created_at=at - 2 * MINUTE)
    attempt = DeliveryAttempt.objects.create(
        event=alert, number=1, started_at=at - MINUTE, possible_send_at=at - MINUTE,
    )
    attempt.finished_at = at
    if accepted:
        attempt.result, attempt.message_id = DeliveryResult.ACCEPTED, 17
        alert.status = DeliveryStatus.SENT
    else:
        attempt.result, attempt.error_code = DeliveryResult.UNCERTAIN, DeliveryError.TIMEOUT
        alert.status = DeliveryStatus.UNCERTAIN
    attempt.save()
    alert.save(update_fields=["status"])


@override_settings(
    TELEGRAM_REAL_ENABLED=False, TELEGRAM_SENDER=False, TELEGRAM_TOKEN_FILE=None,
    TELEGRAM_ALLOWED_HOST="inbox.private.example", TELEGRAM_PRIVATE_ORIGIN="https://inbox.private.example",
)
class DigestTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.scenario = create_inbox_scenario()
        cls.preferences = activate(NotificationPreferences())

    def build(self, at=CUTOFF, **kwargs):
        return build_due_digests(clock=ScenarioClock(at), **kwargs).digests

    def test_a16_exact_members_order_and_receipt_then_quiet_day(self):
        queued = set(ProcrastinateJob.objects.values_list("pk", flat=True))
        other = record(self.preferences, self.scenario.orla_h17)
        medium = record(self.preferences, self.scenario.h18)
        high = record(self.preferences, self.scenario.h17_v2, alert=True)
        finish_alert(high, at=CUTOFF, accepted=True)
        clock = self.scenario.clock
        self.assertEqual(build_due_digests(clock=clock).digests, ())
        clock.advance(15 * MINUTE)
        with self.assertNoLogs("notifications"):
            [digest] = build_due_digests(clock=clock).digests
            summary = digest.event
            text = NotificationMessage(summary).text
        self.assertEqual((summary.local_date, summary.cutoff_at, summary.time_zone),
                         (CUTOFF.date(), CUTOFF, "Europe/Paris"))
        self.assertEqual((summary.kind, summary.status), (EventKind.SUMMARY, DeliveryStatus.PENDING))
        self.assertEqual(list(summary.members.values_list("item_id", "already_alerted")), [
            (high.pk, True), (medium.pk, False), (other.pk, False),
        ])
        self.assertEqual(digest.initial_blocks, ())
        self.assertTrue(f"Company #{self.scenario.bruma.pk} · 2 changes · 1 already alerted" in text)
        self.assertTrue(f"Company #{self.scenario.orla.pk} · 1 change" in text)
        self.assertTrue(
            f"Assessment #{high.assessment_id} · High priority · Low confidence · Already alerted" in text
        )
        self.assertTrue(f"Assessment #{medium.assessment_id} · Medium priority · High confidence · New" in text)
        self.assertEqual(self.build(), ())
        self.assertEqual(self.build(CUTOFF + DAY), ())
        self.assertEqual(NotificationEvent.objects.count(), 2)
        self.assertEqual(DeliveryAttempt.objects.count(), 1)
        self.assertEqual(set(ProcrastinateJob.objects.values_list("pk", flat=True)), queued)

    def test_status_without_receipt_and_uncertain_submission_are_not_confirmations(self):
        high = record(self.preferences, self.scenario.h17_v2, alert=True)
        finish_alert(high, at=CUTOFF, accepted=False)
        critical = create_assessment(self.scenario.unassessed, priority="critical", at=CUTOFF)
        other = record(self.preferences, critical, alert=True)
        NotificationEvent.objects.filter(item=other).update(status=DeliveryStatus.SENT)
        [digest] = self.build()
        self.assertEqual(list(digest.event.members.values_list("already_alerted", flat=True)), [False, False])

    def test_delayed_run_does_not_count_receipts_after_the_scheduled_cutoff(self):
        high = record(self.preferences, self.scenario.h17_v2, alert=True)
        finish_alert(high, at=CUTOFF + MINUTE, accepted=True)
        [digest] = self.build(CUTOFF + 5 * MINUTE)
        self.assertFalse(digest.event.members.get().already_alerted)

    def test_late_receipt_and_replay_cannot_rewrite_the_cutoff(self):
        high = record(self.preferences, self.scenario.h17_v2, alert=True)
        [digest] = self.build()
        self.assertFalse(digest.event.members.get().already_alerted)
        finish_alert(high, at=CUTOFF + MINUTE, accepted=True)
        self.assertEqual(self.build(CUTOFF + MINUTE), ())
        self.assertEqual(self.build(CUTOFF + DAY), ())
        self.assertFalse(SummaryMember.objects.get().already_alerted)

    def test_delayed_start_includes_1759_and_1800_but_defers_1801(self):
        for offset, assessment in enumerate(
            (self.scenario.h17_v2, self.scenario.h18, self.scenario.orla_h17), start=-1,
        ):
            Assessment.objects.filter(pk=assessment.pk).update(assessed_at=CUTOFF + offset * MINUTE)
            record(self.preferences, assessment)
        [today] = self.build(CUTOFF + 5 * MINUTE)
        self.assertEqual(list(today.event.members.values_list("item__assessment_id", flat=True)),
                         [self.scenario.h17_v2.pk, self.scenario.h18.pk])
        self.assertEqual(self.build(CUTOFF + DAY - timedelta(microseconds=1)), ())
        [tomorrow] = self.build(CUTOFF + DAY)
        self.assertEqual(tomorrow.event.members.get().item.assessment, self.scenario.orla_h17)

    def test_restart_closes_due_days_in_order_and_skips_empty_days(self):
        old = record(self.preferences, self.scenario.h17_v1)
        Assessment.objects.filter(pk=self.scenario.h18.pk).update(assessed_at=CUTOFF + MINUTE)
        recent = record(self.preferences, self.scenario.h18)
        first, second = self.build(CUTOFF + 3 * DAY)
        self.assertLess(first.event.pk, second.event.pk)
        self.assertEqual((first.event.cutoff_at, first.event.members.get().item), (CUTOFF - DAY, old))
        self.assertEqual((second.event.cutoff_at, second.event.members.get().item), (CUTOFF + DAY, recent))
        self.assertEqual(self.build(CUTOFF + 3 * DAY), ())

    def test_budget_only_day_has_no_summary_and_next_open_day_can_take_late_work(self):
        NotificationEvent.record_budget(
            preferences=self.preferences,
            exhaustion=BudgetExhaustionEvent.objects.create(period=self.scenario.period),
        )
        run = build_due_digests(clock=ScenarioClock(CUTOFF))
        self.assertEqual((run.digests, run.closed_through), ((), CUTOFF.date()))
        self.assertEqual(NotificationEvent.objects.get().kind, EventKind.BUDGET)
        late = record(self.preferences, self.scenario.h18)
        self.assertEqual(self.build(closed_through=run.closed_through), ())
        [digest] = self.build(CUTOFF + DAY, closed_through=run.closed_through)
        self.assertEqual((digest.event.cutoff_at, digest.event.members.get().item), (CUTOFF + DAY, late))

    def test_changed_recipient_disabled_or_incomplete_settings_never_redirect_items(self):
        old = record(self.preferences, self.scenario.h17_v2)
        self.preferences.enabled = False
        self.preferences.save()
        self.assertEqual(self.build(), ())
        activate(self.preferences, chat_id=873214965)
        current = record(self.preferences, self.scenario.h18)
        with self.settings(CREDENTIALS_MASTER_KEY_FILE=None):
            self.assertEqual(self.build(), ())
        [digest] = self.build()
        self.assertEqual(digest.event.members.get().item, current)
        self.assertFalse(SummaryMember.objects.filter(item=old).exists())

    def test_non_paris_local_date_and_naive_clock(self):
        self.preferences.time_zone = "Asia/Tokyo"
        self.preferences.summary_time = time(2)
        self.preferences.save()
        record(self.preferences, self.scenario.h18)
        with self.assertRaises(ValueError):
            build_due_digests(clock=lambda: CUTOFF.replace(tzinfo=None))
        [digest] = self.build()
        self.assertEqual((digest.event.local_date, digest.event.cutoff_at), (date(2026, 12, 21), CUTOFF))

    def test_spring_gap_closes_at_0300_and_returns_to_0230_the_next_day(self):
        self.preferences.summary_time = time(2, 30)
        self.preferences.save()
        spring = datetime(2027, 3, 28, 1, tzinfo=UTC)
        for offset, assessment in enumerate((self.scenario.h17_v2, self.scenario.h18)):
            Assessment.objects.filter(pk=assessment.pk).update(assessed_at=spring + offset * MINUTE)
            record(self.preferences, assessment)
        self.assertEqual(self.build(spring - timedelta(microseconds=1)), ())
        [first] = self.build(spring)
        self.assertEqual(first.event.members.get().item.assessment, self.scenario.h17_v2)
        [second] = self.build(spring + DAY)
        self.assertEqual(second.event.cutoff_at, spring + DAY - 30 * MINUTE)
        self.assertEqual(second.event.members.get().item.assessment, self.scenario.h18)

    def test_first_and_second_occurrence_share_a_single_digest(self):
        self.preferences.summary_time = time(2, 30)
        self.preferences.save()
        first = datetime(2027, 10, 31, 0, 30, tzinfo=UTC)
        Assessment.objects.filter(pk=self.scenario.h18.pk).update(assessed_at=first)
        record(self.preferences, self.scenario.h18)
        [digest] = self.build(first)
        self.assertEqual(digest.event.cutoff_at, first)
        self.assertEqual(self.build(first + timedelta(hours=1)), ())
        self.assertEqual(NotificationEvent.objects.count(), 1)

    def test_unaccepted_batch_cannot_create_a_digest(self):
        assessment = self.scenario.h17_v1
        batch = InitialBatch.objects.create(
            company_source=assessment.resource.company_source, version=1, request_id=uuid4(),
            estimate={}, conditions={},
        )
        member = BatchMember.objects.create(
            batch=batch, resource=assessment.resource, observation=assessment.observation, position=1, eligible=True,
        )
        record(self.preferences, assessment, member=member)
        self.assertEqual(self.build(), ())
        BatchDecision.objects.create(batch=batch, action=BatchDecision.Action.REJECTED)
        self.assertEqual(self.build(), ())
        self.assertFalse(NotificationEvent.objects.exists())

    def test_initial_batch_block_is_frozen_and_a_late_result_is_included_only_once(self):
        query = create_company_query("Fictional Orchard", "orchard.example")
        at = CUTOFF - 10 * MINUTE
        observations = record_page(query, [make_reference(name, at) for name in ("A", "B", "C")], at)
        batch = InitialBatch.objects.create(
            company_source=query.company_source, version=1, request_id=uuid4(), estimate={}, conditions={},
        )
        BatchDecision.objects.create(batch=batch, action=BatchDecision.Action.ACCEPTED)
        members = [BatchMember.objects.create(
            batch=batch, resource=observation.resource, observation=observation, position=index, eligible=True,
        ) for index, observation in enumerate(observations.values(), start=1)]
        items = [record(self.preferences, create_assessment(member.observation, priority="high", at=at),
                        member=member) for member in members[:2]]
        [first] = self.build()
        expected = (InitialBatchBlock(query.company_source.company_id, batch.pk, tuple(i.pk for i in items), 1),)
        self.assertEqual(first.initial_blocks, expected)
        self.assertEqual(self.build(), ())
        late = record(self.preferences, create_assessment(
            members[2].observation, priority="critical", at=CUTOFF + MINUTE,
        ), member=members[2])
        [second] = self.build(CUTOFF + DAY)
        self.assertEqual(second.initial_blocks, ())
        self.assertEqual(second.event.members.get().item, late)
        self.assertEqual(initial_batch_blocks(NotificationEvent.objects.get(pk=first.event.pk)), expected)
        self.assertFalse(NotificationEvent.objects.filter(kind=EventKind.ALERT).exists())
        self.assertEqual(self.build(CUTOFF + 2 * DAY), ())


@override_settings(TELEGRAM_REAL_ENABLED=False, TELEGRAM_SENDER=False)
class DigestTransactionTests(TransactionTestCase):
    participate = test_budget_races.BudgetRaceTests.participate
    wait_for_blockers = test_budget_races.BudgetRaceTests.wait_for_blockers
    collect = test_budget_races.BudgetRaceTests.collect

    def setUp(self):
        self.scenario = create_inbox_scenario()
        self.preferences = activate(NotificationPreferences())
        self.first = record(self.preferences, self.scenario.h17_v2)
        self.clock = ScenarioClock(CUTOFF)

    def test_two_executors_contend_on_the_installation_and_create_one_summary(self):
        second = record(self.preferences, self.scenario.h18)
        self.observer = psycopg.connect(**connection.get_connection_params(), autocommit=True)
        self.addCleanup(self.observer.close)
        self.observer.execute("SET statement_timeout = '2s'")
        self.observer_pid = self.observer.info.backend_pid
        barrier, pids = Barrier(3, timeout=10), [None, None]

        def build(index):
            return len(build_due_digests(clock=self.clock).digests)

        with ThreadPoolExecutor(max_workers=2) as pool:
            with transaction.atomic():
                NotificationPreferences.objects.select_for_update().get()
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    blocker = cursor.fetchone()[0]
                futures = [pool.submit(self.participate, index, barrier, pids, build) for index in range(2)]
                barrier.wait()
                self.wait_for_blockers(pids, blocker)
            outcomes = self.collect(futures, pids)
        self.assertEqual([error for _, error in outcomes], [None, None])
        self.assertCountEqual([count for count, _ in outcomes], [0, 1])
        self.assertEqual(list(NotificationEvent.objects.get().members.values_list("item_id", flat=True)),
                         [self.first.pk, second.pk])
        self.assertEqual(build_due_digests(clock=self.clock).digests, ())

    def test_uncommitted_item_misses_closed_snapshot_and_survives_for_next_day(self):
        def close_on_another_connection():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '5s'")
                return build_due_digests(clock=self.clock).digests
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                late = record(self.preferences, self.scenario.h18)
                [first] = pool.submit(close_on_another_connection).result(timeout=10)
                self.assertEqual(first.event.members.get().item, self.first)
        self.assertEqual(build_due_digests(clock=self.clock).digests, ())
        self.clock.advance(DAY)
        [second] = build_due_digests(clock=self.clock).digests
        self.assertEqual(second.event.members.get().item, late)
        self.assertEqual(first.event.members.get().item, self.first)
        self.assertEqual(SummaryMember.objects.count(), 2)

    def test_failure_after_member_insert_rolls_back_event_and_all_members(self):
        record(self.preferences, self.scenario.h18)
        insert = SummaryMember.objects.bulk_create

        def fail_after_insert(rows):
            insert(rows)
            self.assertEqual(NotificationEvent.objects.get().members.count(), 2)
            raise RuntimeError("Fictional cutoff failure")

        with patch.object(SummaryMember.objects, "bulk_create", side_effect=fail_after_insert):
            with self.assertRaisesRegex(RuntimeError, "Fictional cutoff failure"):
                build_due_digests(clock=self.clock)
        self.assertFalse(NotificationEvent.objects.exists())
        self.assertFalse(SummaryMember.objects.exists())
        [retry] = build_due_digests(clock=self.clock).digests
        self.assertEqual(retry.event.members.count(), 2)
