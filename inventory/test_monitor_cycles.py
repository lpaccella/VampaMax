from datetime import UTC, datetime, timedelta, timezone

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase

from companies.models import Company, CompanySource, Source

from .models import (
    MonitorCycle,
    MonitorParticipation,
    MonitorParticipationStatus,
    SearchRun,
    SearchRunOrigin,
    SearchRunStatus,
)


class MonitorCycleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="Bruma Nácar")
        cls.other_company = Company.objects.create(name="Orla Junco")
        cls.source = CompanySource.objects.create(
            company=cls.company, source=Source.GRAYHATWARFARE,
        )
        cls.same_company_source = CompanySource.objects.create(
            company=cls.company, source=Source.GITHUB,
        )
        cls.other_company_source = CompanySource.objects.create(
            company=cls.other_company, source=Source.GRAYHATWARFARE,
        )
        cls.due_at = datetime(2027, 2, 28, 9, tzinfo=UTC)
        cls.cycle = MonitorCycle.objects.create(company=cls.company, due_at=cls.due_at)

    def test_two_companies_can_share_a_due_instant(self):
        other_cycle = MonitorCycle.objects.create(company=self.other_company, due_at=self.due_at)
        self.assertNotEqual(other_cycle.pk, self.cycle.pk)
        self.assertEqual(MonitorCycle.objects.filter(due_at=self.due_at).count(), 2)

    def test_same_company_cannot_repeat_a_due_instant_in_another_time_zone(self):
        equivalent_due_at = self.due_at.astimezone(timezone(timedelta(hours=1)))
        with self.assertRaises(IntegrityError), transaction.atomic():
            MonitorCycle.objects.create(company=self.company, due_at=equivalent_due_at)

    def test_source_can_participate_only_once_per_cycle(self):
        MonitorParticipation.objects.create(cycle=self.cycle, company_source=self.source)
        with self.assertRaises(IntegrityError), transaction.atomic():
            MonitorParticipation.objects.create(cycle=self.cycle, company_source=self.source)
        MonitorParticipation.objects.create(
            cycle=self.cycle, company_source=self.same_company_source,
        )
        next_cycle = MonitorCycle.objects.create(
            company=self.company, due_at=self.due_at + timedelta(days=1),
        )
        MonitorParticipation.objects.create(cycle=next_cycle, company_source=self.source)

    def test_create_rejects_source_from_another_company(self):
        with self.assertRaisesMessage(ValidationError, "must belong to the cycle's company"):
            MonitorParticipation.objects.create(
                cycle_id=self.cycle.pk, company_source_id=self.other_company_source.pk,
            )

    def test_create_rejects_run_from_another_source(self):
        run = SearchRun.objects.create(
            company_source=self.same_company_source, origin=SearchRunOrigin.SCHEDULED,
        )
        with self.assertRaisesMessage(ValidationError, "participation's source"):
            MonitorParticipation.objects.create(
                cycle=self.cycle, company_source=self.source, search_run=run,
            )

    def test_partial_save_validates_the_links_that_will_be_persisted(self):
        participation = MonitorParticipation.objects.create(
            cycle=self.cycle, company_source=self.source,
        )
        run = SearchRun.objects.create(
            company_source=self.same_company_source, origin=SearchRunOrigin.SCHEDULED,
        )
        participation.company_source = self.same_company_source
        participation.search_run_id = run.pk
        with self.assertRaisesMessage(ValidationError, "participation's source"):
            participation.save(update_fields=["search_run"])
        participation.refresh_from_db()
        self.assertEqual(participation.company_source, self.source)
        self.assertIsNone(participation.search_run_id)

    def test_historical_run_remains_manual_and_cannot_be_claimed(self):
        run = SearchRun.objects.create(company_source=self.source, status=SearchRunStatus.COMPLETED)
        self.assertEqual(
            SearchRun.objects.get(origin=SearchRunOrigin.MANUAL, monitor_participation__isnull=True),
            run,
        )
        with self.assertRaisesMessage(ValidationError, "run must be scheduled"):
            MonitorParticipation.objects.create(
                cycle=self.cycle, company_source=self.source, search_run=run,
            )

    def test_waiting_participation_can_be_saved_before_starting_a_run(self):
        participation = MonitorParticipation.objects.create(
            cycle=self.cycle, company_source=self.source,
            status=MonitorParticipationStatus.WAITING, reason_code="active_run",
        )
        participation.refresh_from_db()
        self.assertEqual(participation.status, MonitorParticipationStatus.WAITING)
        self.assertEqual(participation.reason_code, "active_run")
        self.assertIsNone(participation.search_run_id)

        run = SearchRun.objects.create(company_source=self.source, origin=SearchRunOrigin.SCHEDULED)
        participation.search_run = run
        participation.status = MonitorParticipationStatus.STARTED
        participation.reason_code = ""
        participation.save(update_fields=["search_run", "status", "reason_code"])
        self.assertEqual(run.monitor_participation, participation)
        participation.refresh_from_db()
        self.assertEqual(participation.status, MonitorParticipationStatus.STARTED)
        self.assertEqual(participation.reason_code, "")

    def test_scheduled_run_cannot_be_linked_to_two_cycles(self):
        run = SearchRun.objects.create(company_source=self.source, origin=SearchRunOrigin.SCHEDULED)
        MonitorParticipation.objects.create(
            cycle=self.cycle, company_source=self.source, search_run=run,
        )
        next_cycle = MonitorCycle.objects.create(
            company=self.company, due_at=self.due_at + timedelta(days=1),
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            MonitorParticipation.objects.create(
                cycle=next_cycle, company_source=self.source, search_run=run,
            )

    def test_manual_and_scheduled_runs_share_the_active_source_limit(self):
        SearchRun.objects.create(company_source=self.source)
        with self.assertRaises(IntegrityError), transaction.atomic():
            SearchRun.objects.create(company_source=self.source, origin=SearchRunOrigin.SCHEDULED)
