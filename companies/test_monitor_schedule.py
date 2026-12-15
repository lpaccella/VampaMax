from datetime import datetime, time, timezone

from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase

from .models import Company


class MonitorScheduleTests(TestCase):
    def test_schedule_round_trip_and_constraints(self):
        company = Company.objects.create(
            name="Bruma", monitoring_interval="1mo", time_zone="Europe/Paris",
            monitor_active=True, monitor_next_due_at=datetime(2027, 2, 28, 1, 30, tzinfo=timezone.utc),
            monitor_anchor_day=31, monitor_anchor_time=time(2, 30),
        )
        company.refresh_from_db()
        self.assertEqual(company.monitor_anchor_day, 31)
        self.assertEqual(company.monitor_anchor_time, time(2, 30))
        self.assertEqual(company.monitor_next_due_at, datetime(2027, 2, 28, 1, 30, tzinfo=timezone.utc))
        for values in (
            {"monitor_active": True},
            {"monitor_anchor_day": 32},
            {"monitor_anchor_day": None},
        ):
            with self.subTest(values=values), self.assertRaises(IntegrityError), transaction.atomic():
                if values == {"monitor_active": True}:
                    Company.objects.create(name="Invalid", **values)
                else:
                    Company.objects.filter(pk=company.pk).update(**values)


class MonitorMigrationTests(TransactionTestCase):
    def test_existing_schedule_is_preserved_and_inactive(self):
        executor = MigrationExecutor(connection)
        executor.migrate([("companies", "0005_credentials")])
        old_apps = executor.loader.project_state([("companies", "0005_credentials")]).apps
        old_company = old_apps.get_model("companies", "Company")
        company = old_company.objects.create(name="Existing", monitoring_interval="1mo", time_zone="Europe/Paris")
        try:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())
            company = Company.objects.get(pk=company.pk)
            self.assertEqual((company.monitoring_interval, company.time_zone), ("1mo", "Europe/Paris"))
            self.assertFalse(company.monitor_active)
            self.assertIsNone(company.monitor_next_due_at)
            with connection.cursor() as cursor:
                cursor.execute("SELECT COUNT(*) FROM procrastinate_jobs")
                self.assertEqual(cursor.fetchone()[0], 0)
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())
