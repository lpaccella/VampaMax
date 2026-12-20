from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, time, timedelta, timezone
from unittest.mock import patch

import psycopg
from django.db import connection, connections, transaction
from django.test import TransactionTestCase

from jobs.testing import clean_created_queue_rows_after_test

from companies.models import Company, Source

from .dispatch import claim_due_cycles
from .models import MonitorCycle, MonitorParticipation, MonitorParticipationStatus, SearchRun


class ClaimDueCyclesTests(TransactionTestCase):
    now = datetime(2027, 2, 3, 16, tzinfo=UTC)
    due_at = datetime(2027, 2, 1, 15, tzinfo=UTC)
    latest = datetime(2027, 2, 3, 15, tzinfo=UTC)
    following = datetime(2027, 2, 4, 15, tzinfo=UTC)

    def setUp(self):
        clean_created_queue_rows_after_test(self)
        self.company = self.make_company("Bruma Nácar")
        self.source = self.company.sources.create(source=Source.GRAYHATWARFARE, enabled=True)
        self.observer = psycopg.connect(**connection.get_connection_params(), autocommit=True)
        self.addCleanup(self.observer.close)

    def make_company(self, name, **overrides):
        return Company.objects.create(name=name, **({
            "monitor_active": True,
            "monitor_next_due_at": self.due_at,
            "monitoring_interval": Company.MonitoringInterval.TWENTY_FOUR_HOURS,
            "time_zone": "UTC",
            "monitor_anchor_day": 1,
            "monitor_anchor_time": time(15),
        } | overrides))

    def claim(self, **kwargs):
        return claim_due_cycles(clock=lambda: self.now, **kwargs)

    def claim_from_another_connection(self, **kwargs):
        try:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '2s'")
                return self.claim(**kwargs)
        finally:
            connections.close_all()

    def observed_state(self):
        with self.observer.cursor() as cursor:
            cursor.execute(
                "SELECT monitor_next_due_at FROM companies_company WHERE id = %s",
                [self.company.pk],
            )
            due_at = cursor.fetchone()[0]
            cursor.execute("SELECT id, due_at FROM inventory_monitorcycle ORDER BY id")
            cycles = cursor.fetchall()
            cursor.execute(
                "SELECT cycle_id, company_source_id FROM inventory_monitorparticipation "
                "ORDER BY id"
            )
            return due_at, cycles, cursor.fetchall()

    def test_claims_only_latest_due_instant_and_keeps_source_participation_pending(self):
        unconfigured_connector = self.company.sources.create(source=Source.GITHUB, enabled=True)
        disabled = self.company.sources.create(source=Source.URLSCAN)
        [cycle_id] = claim_due_cycles(
            clock=lambda: self.now.astimezone(timezone(timedelta(hours=2)))
        )
        self.assertEqual(MonitorCycle.objects.get(pk=cycle_id).due_at, self.latest)
        self.company.refresh_from_db()
        self.assertEqual(self.company.monitor_next_due_at, self.following)
        self.assertCountEqual(
            MonitorParticipation.objects.values_list("company_source_id", "status", "search_run_id"),
            [
                (source.pk, MonitorParticipationStatus.PENDING, None)
                for source in (self.source, unconfigured_connector, disabled)
            ],
        )
        self.assertFalse(SearchRun.objects.exists())
        self.assertEqual(self.claim(), [])
        self.assertEqual(MonitorCycle.objects.count(), 1)

    def test_monthly_catch_up_uses_original_local_anchor_across_dst(self):
        Company.objects.filter(pk=self.company.pk).update(
            monitoring_interval=Company.MonitoringInterval.ONE_CALENDAR_MONTH,
            time_zone="Europe/Paris",
            monitor_next_due_at=datetime(2027, 1, 28, 1, 30, tzinfo=UTC),
            monitor_anchor_day=28,
            monitor_anchor_time=time(2, 30),
        )
        latest = datetime(2027, 3, 28, 1, 30, tzinfo=UTC)
        [cycle_id] = claim_due_cycles(clock=lambda: latest)
        self.assertEqual(MonitorCycle.objects.get(pk=cycle_id).due_at, latest)
        self.company.refresh_from_db()
        self.assertEqual(
            self.company.monitor_next_due_at, datetime(2027, 4, 28, 0, 30, tzinfo=UTC)
        )

    def test_ignores_paused_companies_and_future_dates(self):
        paused = self.make_company("Paused", monitor_active=False)
        future_due = self.now + timedelta(seconds=1)
        future = self.make_company("Future", monitor_next_due_at=future_due)
        [cycle_id] = self.claim()
        self.assertEqual(MonitorCycle.objects.get(pk=cycle_id).company_id, self.company.pk)
        paused.refresh_from_db()
        future.refresh_from_db()
        self.assertEqual(paused.monitor_next_due_at, self.due_at)
        self.assertEqual(future.monitor_next_due_at, future_due)

    def test_two_claimants_create_one_cycle_and_commit_schedule_and_sources_together(self):
        with ThreadPoolExecutor(max_workers=1) as executor:
            with transaction.atomic():
                [cycle_id] = self.claim()
                self.assertEqual(self.observed_state(), (self.due_at, [], []))
                contender = executor.submit(self.claim_from_another_connection)
                self.assertEqual(contender.result(timeout=5), [])

        self.assertEqual(
            self.observed_state(),
            (self.following, [(cycle_id, self.latest)], [(cycle_id, self.source.pk)]),
        )
        self.assertEqual(self.claim(), [])

    def test_exception_before_schedule_advance_rolls_back_cycle_and_participations(self):
        def fail_before_advance(*args, **kwargs):
            self.assertEqual(MonitorCycle.objects.count(), 1)
            self.assertEqual(MonitorParticipation.objects.count(), 1)
            self.assertEqual(self.observed_state(), (self.due_at, [], []))
            raise RuntimeError("Fixture failure before schedule advance")

        with patch.object(Company, "save", side_effect=fail_before_advance):
            with self.assertRaisesRegex(RuntimeError, "Fixture failure"):
                self.claim()

        self.assertEqual(self.observed_state(), (self.due_at, [], []))
        self.assertEqual(len(self.claim()), 1)

    def test_locked_company_does_not_consume_the_batch_slot(self):
        other = self.make_company("Orla Junco", monitor_next_due_at=self.latest)
        with ThreadPoolExecutor(max_workers=1) as executor:
            with transaction.atomic():
                Company.objects.select_for_update().get(pk=self.company.pk)
                contender = executor.submit(self.claim_from_another_connection, batch_size=1)
                [cycle_id] = contender.result(timeout=5)
                self.assertEqual(MonitorCycle.objects.get(pk=cycle_id).company, other)
                self.company.refresh_from_db()
                self.assertEqual(self.company.monitor_next_due_at, self.due_at)

        [cycle_id] = self.claim(batch_size=1)
        self.assertEqual(MonitorCycle.objects.get(pk=cycle_id).company, self.company)

    def test_preserves_an_existing_cycle_and_its_participation(self):
        cycle = MonitorCycle.objects.create(company=self.company, due_at=self.latest)
        participation = MonitorParticipation.objects.create(
            cycle=cycle, company_source=self.source, status=MonitorParticipationStatus.WAITING,
            reason_code="active_run",
        )
        self.assertEqual(self.claim(), [])
        participation.refresh_from_db()
        self.assertEqual(participation.reason_code, "active_run")
        self.assertEqual(participation.status, MonitorParticipationStatus.WAITING)
        self.assertEqual(
            self.observed_state(),
            (self.following, [(cycle.pk, self.latest)], [(cycle.pk, self.source.pk)]),
        )
