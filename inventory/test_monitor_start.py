from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, time
from unittest.mock import patch

import psycopg
from django.db import connection, connections, transaction
from django.test import TransactionTestCase, override_settings

from jobs.testing import clean_created_queue_rows_after_test

from companies.models import Company, CompanyQuery, Source

from .dispatch import start_pending_participations
from .models import (
    MonitorCycle, MonitorParticipation, MonitorParticipationStatus, SearchRun, SearchRunOrigin,
    SearchRunStatus,
)
from .services import start_search
from .tasks import run_search_page


@override_settings(INVENTORY_REAL_ENABLED=False)
class MonitorStartTests(TransactionTestCase):
    due_at = datetime(2027, 2, 1, 15, tzinfo=UTC)
    literal = '  "Bruma Nácar" {dominio}  '

    def setUp(self):
        clean_created_queue_rows_after_test(self)
        self.participation = self.make_participation("Bruma Nácar")
        self.source = self.participation.company_source
        self.company = self.source.company
        self.observer = psycopg.connect(**connection.get_connection_params(), autocommit=True)
        self.addCleanup(self.observer.close)
        self.addCleanup(self.delete_queue_jobs)

    def make_participation(self, name):
        company = Company.objects.create(
            name=name, monitor_active=True, monitor_next_due_at=self.due_at,
            monitoring_interval=Company.MonitoringInterval.TWENTY_FOUR_HOURS,
            time_zone="UTC", monitor_anchor_day=1, monitor_anchor_time=time(15),
        )
        source = company.sources.create(source=Source.GRAYHATWARFARE, enabled=True)
        source.queries.create(kind=CompanyQuery.Kind.LITERAL, original_text=self.literal, enabled=True)
        cycle = MonitorCycle.objects.create(company=company, due_at=self.due_at)
        return MonitorParticipation.objects.create(cycle=cycle, company_source=source)

    @staticmethod
    def delete_queue_jobs():
        with connection.cursor() as cursor:
            cursor.execute(
                "DELETE FROM procrastinate_jobs WHERE task_name = %s", [run_search_page.name]
            )

    def observed_state(self):
        with self.observer.cursor() as cursor:
            cursor.execute("SELECT id, origin FROM inventory_searchrun ORDER BY id")
            runs = cursor.fetchall()
            cursor.execute(
                "SELECT search_run_id, status FROM inventory_monitorparticipation WHERE id = %s",
                [self.participation.pk],
            )
            participation = cursor.fetchone()
            cursor.execute(
                "SELECT (args->>'search_run_id')::bigint, status FROM procrastinate_jobs "
                "WHERE task_name = %s ORDER BY id", [run_search_page.name],
            )
            return runs, participation, cursor.fetchall()

    @staticmethod
    def start_from_another_connection(batch_size=50):
        try:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '2s'")
                return start_pending_participations(batch_size=batch_size)
        finally:
            connections.close_all()

    def assert_participation(self, status, reason, run_id=None):
        self.participation.refresh_from_db()
        self.assertEqual(self.participation.status, status)
        self.assertEqual(self.participation.reason_code, reason)
        self.assertEqual(self.participation.search_run_id, run_id)

    def test_eligible_source_commits_snapshots_link_and_delivery_together(self):
        self.company.domains.create(hostname="bruma.example")
        self.source.queries.create(
            kind=CompanyQuery.Kind.TEMPLATE, original_text=" {empresa} {dominio} ", enabled=True,
        )
        before = self.observed_state()
        with transaction.atomic():
            [run_id] = start_pending_participations()
            run = SearchRun.objects.get(pk=run_id)
            self.assertEqual(list(run.queries.order_by("pk").values_list(
                "original_text", "effective_query",
            )), [
                (self.literal, self.literal),
                (" {empresa} {dominio} ", " Bruma Nácar bruma.example "),
            ])
            self.assert_participation(MonitorParticipationStatus.STARTED, "", run_id)
            self.assertEqual(self.observed_state(), before)

        self.assertEqual(self.observed_state(), (
            [(run_id, SearchRunOrigin.SCHEDULED)],
            (run_id, MonitorParticipationStatus.STARTED), [(run_id, "todo")],
        ))

    def test_disabled_source_is_skipped_for_this_cycle(self):
        self.source.enabled = False
        self.source.save(update_fields=["enabled"])
        self.assertEqual(start_pending_participations(), [])
        self.assert_participation(MonitorParticipationStatus.SKIPPED, "source_disabled")
        self.source.enabled = True
        self.source.save(update_fields=["enabled"])
        self.assertEqual(start_pending_participations(), [])
        self.assertFalse(SearchRun.objects.exists())

    def test_source_without_connector_waits(self):
        source = self.company.sources.create(source=Source.GITHUB, enabled=True)
        self.participation.company_source = source
        self.participation.save(update_fields=["company_source"])
        self.assertEqual(start_pending_participations(), [])
        self.assert_participation(MonitorParticipationStatus.WAITING, "connector_pending")
        self.assertFalse(SearchRun.objects.exists())

    def test_ambiguous_domain_waits_then_starts_after_configuration_is_corrected(self):
        self.company.domains.create(hostname="bruma.example")
        extra_domain = self.company.domains.create(hostname="second.example")
        self.source.queries.create(
            kind=CompanyQuery.Kind.TEMPLATE, original_text="{dominio}", enabled=True,
        )
        self.assertEqual(start_pending_participations(), [])
        self.assert_participation(MonitorParticipationStatus.WAITING, "ambiguous_domain")
        self.assertFalse(SearchRun.objects.exists())
        extra_domain.delete()
        [run_id] = start_pending_participations()
        self.assert_participation(MonitorParticipationStatus.STARTED, "", run_id)

    def test_paused_company_keeps_pending_participation_until_resume(self):
        Company.objects.filter(pk=self.company.pk).update(monitor_active=False)
        self.assertEqual(start_pending_participations(), [])
        self.assert_participation(MonitorParticipationStatus.PENDING, "")
        Company.objects.filter(pk=self.company.pk).update(monitor_active=True)
        self.assertEqual(len(start_pending_participations()), 1)

    def test_failure_after_link_rolls_back_run_link_and_delivery(self):
        before = self.observed_state()
        save = MonitorParticipation.save

        def fail_after_link(participation, **kwargs):
            save(participation, **kwargs)
            self.assertIsNotNone(participation.search_run_id)
            self.assertEqual(self.observed_state(), before)
            raise RuntimeError("Fixture failure after link")

        with patch.object(MonitorParticipation, "save", new=fail_after_link):
            with self.assertRaisesRegex(RuntimeError, "Fixture failure"):
                start_pending_participations()
        self.assertEqual(self.observed_state(), before)
        self.assertEqual(len(start_pending_participations()), 1)

    def test_concurrent_dispatch_starts_only_one_run(self):
        with ThreadPoolExecutor(max_workers=1) as executor:
            with transaction.atomic():
                [run_id] = start_pending_participations()
                contender = executor.submit(self.start_from_another_connection)
                self.assertEqual(contender.result(timeout=5), [])

        self.assertEqual(start_pending_participations(), [])
        self.assertEqual(self.observed_state(), (
            [(run_id, SearchRunOrigin.SCHEDULED)],
            (run_id, MonitorParticipationStatus.STARTED), [(run_id, "todo")],
        ))

    def test_concurrent_manual_start_keeps_its_run_and_dispatch_waits(self):
        with ThreadPoolExecutor(max_workers=1) as executor:
            with transaction.atomic():
                manual = start_search(self.source.pk)
                contender = executor.submit(self.start_from_another_connection)
                self.assertEqual(contender.result(timeout=5), [])

        self.assertEqual(start_pending_participations(), [])
        self.assert_participation(MonitorParticipationStatus.WAITING, "active_search")
        self.assertEqual(self.observed_state(), (
            [(manual.pk, SearchRunOrigin.MANUAL)],
            (None, MonitorParticipationStatus.WAITING), [(manual.pk, "todo")],
        ))
        manual.status = SearchRunStatus.COMPLETED
        manual.save(update_fields=["status"])
        [run_id] = start_pending_participations()
        self.assertNotEqual(run_id, manual.pk)
        self.assert_participation(MonitorParticipationStatus.STARTED, "", run_id)

    def test_locked_source_does_not_consume_the_batch_slot(self):
        other = self.make_participation("Orla Junco")
        with ThreadPoolExecutor(max_workers=1) as executor:
            with transaction.atomic():
                type(self.source).objects.select_for_update(no_key=True).get(pk=self.source.pk)
                contender = executor.submit(self.start_from_another_connection, batch_size=1)
                [run_id] = contender.result(timeout=5)
                other.refresh_from_db()
                self.assertEqual(other.search_run_id, run_id)
                self.assert_participation(MonitorParticipationStatus.PENDING, "")
