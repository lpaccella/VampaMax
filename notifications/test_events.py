import os
import subprocess
import sys
from copy import copy
from datetime import UTC, datetime, timedelta, timezone
from time import monotonic, sleep
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import ProtectedError
from django.test import TestCase, TransactionTestCase

from analysis.models import Assessment, BatchMember, BudgetExhaustionEvent, InitialBatch
from inbox.test_fixtures import create_inbox_scenario

from .models import (
    DeliveryStatus, EventKind, NotificationEvent, NotificationItem, NotificationPreferences, SummaryMember,
)


CUTOFF = datetime(2026, 12, 20, 17, tzinfo=UTC)


def activate(preferences, chat_id=761298341):
    preferences.set_recipient(chat_id)
    preferences.confirm_owner_chat(chat_id=chat_id, chat_type="private")
    preferences.enabled = True
    preferences.save()
    return preferences


class NotificationEventTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.scenario = create_inbox_scenario()
        cls.preferences = activate(NotificationPreferences())

    def record(self, assessment, *, alert=False):
        return NotificationItem.record(preferences=self.preferences, assessment=assessment, alert=alert)

    def summary(self, *items, cutoff=CUTOFF, confirmed=()):
        return NotificationEvent.record_summary(
            preferences=self.preferences, local_date=cutoff.date(), cutoff_at=cutoff,
            items=items, confirmed_item_ids=confirmed,
        )

    def budget(self, episode):
        return NotificationEvent.record_budget(preferences=self.preferences, exhaustion=episode)

    def assert_duplicate(self, instance, **changes):
        duplicate = copy(instance)
        duplicate.pk = None
        for field, value in changes.items():
            setattr(duplicate, field, value)
        with self.assertRaises(IntegrityError) as error, transaction.atomic():
            type(instance).objects.bulk_create([duplicate])
        self.assertEqual(error.exception.__cause__.sqlstate, "23505")

    def test_alert_is_unique_across_replays_and_manual_reassessment(self):
        assessment = self.scenario.h17_v2
        item = self.record(assessment, alert=True)
        self.assertEqual(self.record(assessment, alert=True), item)
        comparison = Assessment.objects.get(pk=assessment.pk)
        comparison.pk = None
        comparison._state.adding = True
        comparison.automatic = False
        comparison.save()
        self.assertIsNone(self.record(comparison, alert=True))
        self.assert_duplicate(item, assessment=comparison)
        self.assert_duplicate(item.alert)
        self.assertEqual(NotificationEvent.objects.get().item.assessment, assessment)
        self.assertEqual(NotificationItem.objects.count(), 1)

    def test_matching_locations_and_distinct_versions_are_independent(self):
        first, current, other = [
            self.record(assessment, alert=True)
            for assessment in (self.scenario.h17_v1, self.scenario.h17_v2, self.scenario.orla_h17)
        ]
        self.assertEqual(first.resource_id, current.resource_id)
        self.assertNotEqual(first.evidence_version, current.evidence_version)
        self.assertEqual(current.resource.path, other.resource.path)
        self.assertNotEqual(current.company_id, other.company_id)
        self.assertEqual(len({first.alert.pk, current.alert.pk, other.alert.pk}), 3)

    def test_mismatched_assessment_and_rewrites_are_rejected(self):
        assessment = self.scenario.h17_v2
        for changes in ({"company": self.scenario.orla}, {"resource": self.scenario.h18.resource},
                        {"evidence_version": self.scenario.h17_v1.evidence_version}):
            fields = dict(company=self.scenario.bruma, resource=assessment.resource,
                          evidence_version=assessment.evidence_version, assessment=assessment,
                          recipient=self.preferences.confirmed_recipient)
            with self.assertRaises(ValidationError):
                NotificationItem.objects.create(**(fields | changes))
        item = self.record(assessment, alert=True)
        with self.assertRaises(ValidationError):
            item.save()
        with self.assertRaises(ValidationError):
            item.alert.save(update_fields=["recipient"])

    def test_initial_member_survives_without_an_alert(self):
        assessment = self.scenario.h17_v1
        batch = InitialBatch.objects.create(
            company_source=assessment.resource.company_source, version=1, request_id=uuid4(),
            estimate={}, conditions={},
        )
        member = BatchMember.objects.create(
            batch=batch, resource=assessment.resource, observation=assessment.observation, position=1, eligible=True,
        )
        options = dict(preferences=self.preferences, batch_member=member)
        with self.assertRaises(ValidationError):
            NotificationItem.record(**options, assessment=assessment, alert=True)
        with self.assertRaises(ValidationError):
            NotificationItem.record(**options, assessment=self.scenario.h17_v2, alert=False)
        item = NotificationItem.record(**options, assessment=assessment, alert=False)
        self.assertEqual(self.record(assessment, alert=True), item)
        self.assertFalse(NotificationEvent.objects.exists())
        self.assertEqual(self.summary(item).members.get().item.batch_member, member)
        with self.assertRaises(ProtectedError):
            member.delete()

    def test_summary_replay_preserves_order_assessments_and_delivery_snapshot(self):
        high = self.record(self.scenario.h17_v2, alert=True)
        medium = self.record(self.scenario.h18)
        other = self.record(self.scenario.orla_h17)
        high.alert.status = DeliveryStatus.UNCERTAIN
        high.alert.save(update_fields=["status"])
        with self.assertRaises(ValidationError):
            self.summary(high, medium, confirmed=[high.pk])
        summary = self.summary(high, medium)
        high.alert.status = DeliveryStatus.SENT
        high.alert.save(update_fields=["status"])
        self.assertEqual(self.summary(other, high, confirmed=[high.pk]), summary)
        self.assertEqual(list(summary.members.values_list("item__assessment_id", "already_alerted")), [
            (self.scenario.h17_v2.pk, False), (self.scenario.h18.pk, False),
        ])
        self.assert_duplicate(summary, cutoff_at=CUTOFF + timedelta(minutes=10))
        tomorrow = self.summary(other, cutoff=CUTOFF + timedelta(days=1))
        self.assertNotEqual(summary.pk, tomorrow.pk)
        self.assertEqual(tomorrow.members.get().item, other)
        self.assertEqual(NotificationEvent.objects.filter(kind=EventKind.ALERT).count(), 1)
        with self.assertRaises(ValidationError):
            summary.members.first().save()

    def test_local_day_differs_from_utc_and_confirmation_is_frozen(self):
        self.preferences.time_zone = "Asia/Tokyo"
        self.preferences.save()
        item = self.record(self.scenario.h17_v2, alert=True)
        item.alert.status = DeliveryStatus.SENT
        item.alert.save(update_fields=["status"])
        local = CUTOFF.astimezone(timezone(timedelta(hours=9)))
        summary = self.summary(item, cutoff=local, confirmed=[item.pk])
        summary.refresh_from_db()
        self.assertEqual(summary.local_date, local.date())
        self.assertNotEqual(summary.local_date, summary.cutoff_at.date())
        self.assertEqual(summary.cutoff_at, CUTOFF)
        self.assertEqual(summary.time_zone, "Asia/Tokyo")
        self.assertTrue(summary.members.get().already_alerted)

    def test_empty_duplicate_late_and_naive_inputs_leave_no_summary(self):
        item = self.record(self.scenario.h18)
        at = item.assessment.assessed_at
        for items, cutoff in (([], at), ([item, item], at), ([item], at - timedelta(seconds=1)),
                              ([item], at.replace(tzinfo=None))):
            with self.assertRaises(ValidationError):
                self.summary(*items, cutoff=cutoff)
        self.assertFalse(NotificationEvent.objects.exists())
        self.assertEqual(self.summary(item, cutoff=at).members.get().item, item)

    def test_item_can_only_be_assigned_once_and_membership_failure_rolls_back(self):
        first = self.record(self.scenario.h17_v2)
        second = self.record(self.scenario.h18)
        original = self.summary(first)
        with self.assertRaises(IntegrityError):
            self.summary(second, first, cutoff=CUTOFF + timedelta(days=1))
        self.assertEqual(NotificationEvent.objects.get(), original)
        self.assertEqual(SummaryMember.objects.get().item, first)

    def test_two_exhaustion_episodes_in_one_period_have_separate_identities(self):
        first = BudgetExhaustionEvent.objects.create(period=self.scenario.period)
        notice = self.budget(first)
        self.assertEqual(self.budget(first), notice)
        self.assert_duplicate(notice)
        first.resolved_at = first.created_at
        first.save(update_fields=["resolved_at"])
        second = BudgetExhaustionEvent.objects.create(period=self.scenario.period)
        self.assertNotEqual(self.budget(second), notice)
        self.assertEqual(NotificationEvent.objects.count(), 2)
        self.assertFalse(NotificationItem.objects.exists())
        with self.assertRaises(ProtectedError):
            first.delete()

    def test_changing_recipient_never_redirects_or_mixes_history(self):
        old = self.record(self.scenario.h17_v2, alert=True)
        episode = BudgetExhaustionEvent.objects.create(period=self.scenario.period)
        original = self.budget(episode)
        previous = NotificationPreferences.objects.get()
        activate(self.preferences, chat_id=873214965)
        with self.assertRaises(ValidationError):
            NotificationEvent.record_budget(preferences=previous, exhaustion=episode)
        new = self.record(self.scenario.h17_v2, alert=True)
        with self.assertRaises(ValidationError):
            self.summary(old, new)
        self.assertNotEqual(self.budget(episode), original)
        old.refresh_from_db()
        self.assertEqual(old.alert.recipient, previous.confirmed_recipient)
        self.assertNotEqual(old.alert.recipient, new.alert.recipient)
        self.assertNotEqual(old.alert.pk, new.alert.pk)
        self.assertEqual(self.summary(new).members.get().item, new)

    def test_database_rejects_mixed_or_missing_targets_and_short_fingerprints(self):
        item = self.record(self.scenario.h18)
        episode = BudgetExhaustionEvent.objects.create(period=self.scenario.period)
        for changes in (
            {"kind": "alert"}, {"kind": "alert", "item": item, "exhaustion": episode},
            {"kind": "summary", "local_date": CUTOFF.date(), "time_zone": "UTC"},
            {"kind": "budget"}, {"kind": "budget", "exhaustion": episode, "item": item},
            {"kind": "unknown"}, {"kind": "alert", "item": item, "recipient": b""},
        ):
            fields = dict(scope=self.preferences, recipient=item.recipient)
            with self.subTest(kind=changes["kind"]), self.assertRaises(IntegrityError) as error, transaction.atomic():
                NotificationEvent.objects.bulk_create([NotificationEvent(**(fields | changes))])
            self.assertEqual(error.exception.__cause__.sqlstate, "23514")

    def test_status_domain_and_protected_history(self):
        item = self.record(self.scenario.h17_v2, alert=True)
        event = item.alert
        self.assertEqual(event.status, "pending")
        for value in ("sending", "sent", "retry_wait", "failed", "uncertain"):
            event.status = value
            event.save(update_fields=["status"])
            event.refresh_from_db()
            self.assertEqual(event.status, value)
        with self.assertRaises(IntegrityError), transaction.atomic():
            NotificationEvent.objects.update(status="unknown")
        summary = self.summary(item)
        for record in (item.assessment, item, summary, self.preferences):
            with self.assertRaises(ProtectedError):
                record.delete()
        for record in (item, event, summary, summary.members.get()):
            self.assertNotIn("761298341", repr(record))
            self.assertNotIn(self.preferences.recipient_ciphertext.decode(), repr(record))
            self.assertFalse({"token", "message", "body", "payload"}.intersection(
                field.name for field in record._meta.fields
            ))

    def test_outer_rollback_removes_items_events_and_members(self):
        with transaction.atomic():
            item = self.record(self.scenario.h17_v2, alert=True)
            self.summary(item)
            self.budget(BudgetExhaustionEvent.objects.create(period=self.scenario.period))
            self.assertEqual(NotificationEvent.objects.count(), 3)
            transaction.set_rollback(True)
        for model in (NotificationItem, NotificationEvent, SummaryMember, BudgetExhaustionEvent):
            self.assertFalse(model.objects.exists())


def competing_writer(assessment_id):
    """Run in a fresh interpreter connected to the same disposable test database."""
    with connection.cursor() as cursor:
        cursor.execute("SET lock_timeout = '15s'")
        cursor.execute("SET statement_timeout = '20s'")
        cursor.execute("SELECT pg_backend_pid()")
        pid = cursor.fetchone()[0]
    item = NotificationItem.record(
        preferences=NotificationPreferences.objects.get(),
        assessment=Assessment.objects.get(pk=assessment_id), alert=True,
    )
    print(pid, item.pk, item.alert.pk)


class NotificationRaceTests(TransactionTestCase):
    def wait_for_unique_conflict(self, name, child):
        deadline = monotonic() + 10
        with connection.cursor() as cursor:
            while monotonic() < deadline and child.poll() is None:
                cursor.execute("SELECT pg_stat_clear_snapshot()")
                cursor.execute(
                    "SELECT pid FROM pg_stat_activity WHERE application_name = %s "
                    "AND datname = current_database() AND pg_backend_pid() = ANY(pg_blocking_pids(pid)) "
                    "AND query LIKE 'INSERT INTO \"notifications_notificationitem\"%%'",
                    [name],
                )
                blocked = cursor.fetchone()
                if blocked:
                    return blocked[0]
                sleep(0.02)
        self.fail("The second process did not wait for the uncommitted item.")

    def race(self, *, rollback):
        scenario = create_inbox_scenario()
        preferences = activate(NotificationPreferences())
        name = f"notification-race-{uuid4().hex}"
        code = (
            "import django, sys; django.setup(); "
            "from notifications.test_events import competing_writer; "
            "competing_writer(int(sys.argv[1]))"
        )
        with transaction.atomic():
            first = NotificationItem.record(preferences=preferences, assessment=scenario.h17_v2, alert=True)
            original = (first.pk, first.alert.pk)
            child = subprocess.Popen(
                [sys.executable, "-c", code, str(scenario.h17_v2.pk)],
                env={**os.environ, "POSTGRES_DB": connection.settings_dict["NAME"], "PGAPPNAME": name},
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            self.addCleanup(child.wait, timeout=5)
            self.addCleanup(child.kill)
            blocked_pid = self.wait_for_unique_conflict(name, child)
            transaction.set_rollback(rollback)
        output, errors = child.communicate(timeout=20)
        self.assertEqual(child.returncode, 0, errors)
        pid, item_id, event_id = map(int, output.split())
        self.assertEqual(pid, blocked_pid)
        self.assertEqual((item_id, event_id) == original, not rollback)
        self.assertEqual(NotificationItem.objects.get().pk, item_id)
        event = NotificationEvent.objects.get()
        self.assertEqual((event.pk, event.item_id), (event_id, item_id))
        self.assertEqual(event.item.assessment_id, scenario.h17_v2.pk)

    def test_waiter_reuses_committed_item_and_alert(self):
        self.race(rollback=False)

    def test_waiter_creates_item_and_alert_after_rollback(self):
        self.race(rollback=True)
