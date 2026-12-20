from datetime import UTC, datetime, time, timedelta
from unittest.mock import patch

from django.conf import settings
from django.db import connection
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from procrastinate.contrib.django import app
from procrastinate.contrib.django.models import ProcrastinateJob
from procrastinate.periodic import PeriodicDeferrer

from jobs.testing import clean_created_queue_rows_after_test

from companies.models import Company, CompanyQuery, Source

from .models import MonitorCycle, MonitorParticipation, MonitorParticipationStatus, SearchRun
from .tasks import monitor_tick, run_search_page


class MonitorTickRegistrationTests(SimpleTestCase):
    def test_worker_registry_includes_monitor_on_maintenance_and_defers_latest_tick(self):
        task = app.tasks["inventory.monitor_tick"]
        self.assertEqual(task.queue, "maintenance")
        self.assertEqual(task.queueing_lock, "inventory.monitor_tick")
        deferrer = PeriodicDeferrer(app.periodic_registry)
        minute = int(datetime(2027, 2, 1, 15, tzinfo=UTC).timestamp())
        latest = minute + settings.MONITOR_TICK_INTERVAL_SECONDS
        matching = [
            (periodic.task, timestamp)
            for periodic, timestamp in deferrer.get_previous_tasks(at=latest + 0.5)
            if periodic.task.name == task.name
        ]
        self.assertEqual(matching, [(task, latest)])
        self.assertEqual(list(deferrer.get_previous_tasks(at=latest + 0.75)), [])


@override_settings(
    INVENTORY_REAL_ENABLED=False, MONITOR_TICK_BATCH_SIZE=1, MONITOR_TICK_INTERVAL_SECONDS=60,
)
class MonitorTickTests(TransactionTestCase):
    due_at = datetime(2027, 2, 1, 15, tzinfo=UTC)
    now = datetime(2027, 2, 3, 16, tzinfo=UTC)
    latest = datetime(2027, 2, 3, 15, tzinfo=UTC)
    following = datetime(2027, 2, 4, 15, tzinfo=UTC)

    def setUp(self):
        clean_created_queue_rows_after_test(self)
        self.addCleanup(self.delete_queue_jobs)
        reader = patch("inventory.tasks.grayhatwarfare.read_page")
        self.read_page = reader.start()
        self.addCleanup(reader.stop)

    @staticmethod
    def delete_queue_jobs():
        with connection.cursor() as cursor:
            cursor.execute(
                "DELETE FROM procrastinate_jobs WHERE task_name = %s", [run_search_page.name]
            )

    def make_source(self, name, *, next_due_at=None, source=Source.GRAYHATWARFARE):
        company = Company.objects.create(
            name=name, monitor_active=True,
            monitor_next_due_at=next_due_at or self.due_at,
            monitoring_interval=Company.MonitoringInterval.TWENTY_FOUR_HOURS,
            time_zone="UTC", monitor_anchor_day=1, monitor_anchor_time=time(15),
        )
        company_source = company.sources.create(source=source, enabled=True)
        company_source.queries.create(
            kind=CompanyQuery.Kind.LITERAL, original_text=f"  {name}  ", enabled=True,
        )
        return company_source

    def tick(self, at=None):
        at = at or self.now
        with patch("inventory.tasks.timezone.now", return_value=at):
            monitor_tick(timestamp=int(at.timestamp()))

    def assert_one_delivery(self, participation):
        participation.refresh_from_db()
        self.assertEqual(participation.status, MonitorParticipationStatus.STARTED)
        run = SearchRun.objects.get()
        self.assertEqual(participation.search_run_id, run.pk)
        delivery = ProcrastinateJob.objects.get(task_name=run_search_page.name)
        self.assertEqual(delivery.args["search_run_id"], run.pk)
        self.read_page.assert_not_called()

    def test_first_tick_claims_latest_overdue_cycle_and_duplicate_does_not_restart(self):
        source = self.make_source("Bruma Nácar")
        self.tick()
        self.tick()
        cycle = MonitorCycle.objects.get(company=source.company)
        self.assertEqual(cycle.due_at, self.latest)
        self.assert_one_delivery(cycle.participations.get())
        source.company.refresh_from_db()
        self.assertEqual(source.company.monitor_next_due_at, self.following)

    def test_next_tick_recovers_after_failure_between_claim_and_start(self):
        source = self.make_source("Bruma Nácar")
        with patch("inventory.tasks.start_pending_participations", side_effect=RuntimeError("crash")):
            with self.assertRaisesRegex(RuntimeError, "crash"):
                self.tick()

        source.company.refresh_from_db()
        self.assertEqual(source.company.monitor_next_due_at, self.following)
        cycle = MonitorCycle.objects.get(company=source.company)
        participation = cycle.participations.get()
        self.assertEqual(participation.status, MonitorParticipationStatus.PENDING)
        self.assertFalse(SearchRun.objects.exists())
        self.assertFalse(ProcrastinateJob.objects.filter(task_name=run_search_page.name).exists())
        self.tick(self.now + timedelta(minutes=1))
        self.tick(self.now + timedelta(minutes=1))
        self.assertEqual(MonitorCycle.objects.get().pk, cycle.pk)
        self.assert_one_delivery(participation)

    def test_waiting_batch_rotates_and_leaves_capacity_for_pending_cycles(self):
        unsupported = self.make_source("Bruma Nácar", next_due_at=self.following, source=Source.GITHUB)
        eligible = self.make_source("Orla Junco", next_due_at=self.following)
        for source in (unsupported, eligible):
            cycle = MonitorCycle.objects.create(company=source.company, due_at=self.due_at)
            MonitorParticipation.objects.create(
                cycle=cycle, company_source=source, status=MonitorParticipationStatus.WAITING,
                reason_code="connector_pending" if source == unsupported else "active_search",
            )
        fresh = self.make_source("Estela Coral")

        # An even minute selects the first wait. The pending cycle still starts.
        self.assertEqual(int(self.now.timestamp()) // 60 % 2, 0)
        self.tick()
        self.assert_one_delivery(fresh.monitor_participations.get())
        self.assertEqual(eligible.monitor_participations.get().status, MonitorParticipationStatus.WAITING)

        self.tick(self.now + timedelta(minutes=1))
        self.assertEqual(eligible.monitor_participations.get().status, MonitorParticipationStatus.STARTED)
        self.assertEqual(unsupported.monitor_participations.get().reason_code, "connector_pending")
        self.assertEqual(SearchRun.objects.count(), 2)
        self.read_page.assert_not_called()
