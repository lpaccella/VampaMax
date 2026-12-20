"""A14: real PostgreSQL contention, durable waits and an independent monitor read."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from uuid import uuid4

from django.db import transaction
from django.test import TransactionTestCase
from django.utils import timezone

from analysis import test_budget_races as races, test_incremental as incremental
from analysis.budget import reserve, settle
from analysis.models import BudgetExhaustionEvent, PendingReservation, MonthlyBudget, LedgerAttempt
from analysis.workflow import execute_attempt
from companies.models import CompanyQuery, Source
from content.models import ContentRequest
from inventory.connectors.contracts import NormalizedReference, PageCoverage, PageResult, StorageLocation
from inventory.models import MonitorCycle, MonitorParticipation, Provenance, SearchRunOrigin, SearchRunStatus
from inventory.runner import create_search_run, run_next_page


class ExhaustionRaceTests(races.BudgetRaceTests):
    def test_a14_wait_survives_settlement_and_monitor_inventory_continues(self):
        self.test_two_seven_dollar_attempts_have_one_winner_with_ten_dollars()
        wait = PendingReservation.objects.get(resolved_at__isnull=True)
        event = BudgetExhaustionEvent.objects.get()
        self.assertEqual(wait.amounts_usd, {"ai": "7.000000"})
        winner = LedgerAttempt.objects.get()

        source = self.company.sources.create(source=Source.GITHUB, enabled=True)
        source.queries.create(kind=CompanyQuery.Kind.LITERAL, original_text="fictional", enabled=True)
        run = create_search_run(source.pk)
        run.origin = SearchRunOrigin.SCHEDULED
        run.save(update_fields=["origin"])
        cycle = MonitorCycle.objects.create(company=self.company, due_at=timezone.now())
        MonitorParticipation.objects.create(cycle=cycle, company_source=source, search_run=run,
                                           status="started")
        reference = NormalizedReference(
            name="Fictional new reference", provider_id="fixture-new", size_bytes=100,
            url="https://example.test/new.txt",
            storage=StorageLocation(storage_type="aws", bucket="fixture", path="new.txt"),
            attribution_evidence=("Fictional association",),
        )
        run_next_page(run.pk, lambda request: PageResult(request=request, coverage=PageCoverage.COMPLETE,
                                                       references=(reference,)))
        run.refresh_from_db()
        self.assertEqual(run.status, SearchRunStatus.COMPLETED)
        resource = source.resources.get()
        request = ContentRequest.objects.create(company=self.company, resource=resource,
                                               provenance=Provenance.objects.get(observation__resource=resource),
                                               reason="Fictional owner review")
        self.assertEqual(request.status, ContentRequest.Status.PENDING)
        self.assertFalse(request.permission_events.exists())

        settle(attempt_id=winner.pk, outcome="billed", amounts_usd={"ai": Decimal(6)})
        self.assertEqual(self.period.available_usd(), Decimal(4))
        barrier = Barrier(3, timeout=10)
        pids = [None, None]
        index = self.work_ids.index(wait.work_id)
        with ThreadPoolExecutor(max_workers=2) as pool:
            with transaction.atomic():
                MonthlyBudget.objects.select_for_update().get(scope="installation")
                from django.db import connection
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    blocker = cursor.fetchone()[0]
                futures = [pool.submit(self.participate, i, barrier, pids,
                                       lambda _: self.reserve_work(index)) for i in range(2)]
                barrier.wait()
                self.wait_for_blockers(pids, blocker)
            outcomes = self.collect(futures, pids)
        self.assertEqual([error for _, error in outcomes], [None, None])
        self.assertEqual([result.status for result, _ in outcomes], ["pending", "pending"])
        self.assertEqual(BudgetExhaustionEvent.objects.count(), 1)
        self.assertEqual(PendingReservation.objects.count(), 1)
        event.refresh_from_db()
        self.assertIsNone(event.resolved_at)
        self.assertFalse(LedgerAttempt.objects.filter(work_id=wait.work_id).exists())

    def test_distinct_concurrent_waits_share_one_installation_event(self):
        self.period.limit_usd = 0
        self.period.save(update_fields=["limit_usd"])
        barrier = Barrier(3, timeout=10)
        pids = [None, None]
        with ThreadPoolExecutor(max_workers=2) as pool:
            with transaction.atomic():
                MonthlyBudget.objects.select_for_update().get(scope="installation")
                from django.db import connection
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    blocker = cursor.fetchone()[0]
                futures = [pool.submit(self.participate, i, barrier, pids, self.reserve_work)
                           for i in range(2)]
                barrier.wait()
                self.wait_for_blockers(pids, blocker)
            outcomes = self.collect(futures, pids)
        self.assertEqual([error for _, error in outcomes], [None, None])
        self.assertEqual([result.status for result, _ in outcomes], ["pending", "pending"])
        self.assertEqual(BudgetExhaustionEvent.objects.count(), 1)
        self.assertEqual(PendingReservation.objects.count(), 2)
        self.assertFalse(LedgerAttempt.objects.exists())

    def test_wait_and_event_rollback_together(self):
        MonthlyBudget.objects.update(limit_usd=0)
        self.period.limit_usd = 0
        self.period.save(update_fields=["limit_usd"])
        with self.assertRaises(RuntimeError):
            with transaction.atomic():
                self.reserve_work(0)
                raise RuntimeError("Fictional rollback")
        self.assertFalse(BudgetExhaustionEvent.objects.exists())
        self.assertFalse(PendingReservation.objects.exists())

    def test_episode_closes_on_admission_and_next_wait_creates_new_event(self):
        first = self.reserve_work(0)
        self.reserve_work(1)
        event = BudgetExhaustionEvent.objects.get()
        settle(attempt_id=first.attempt_id, outcome="not_sent")
        self.assertEqual(self.reserve_work(1).status, "admitted")
        event.refresh_from_db()
        self.assertIsNotNone(event.resolved_at)
        self.assertFalse(PendingReservation.objects.filter(resolved_at__isnull=True).exists())
        self.work_ids[0] = uuid4()
        self.reserve_work(0)
        self.assertEqual(BudgetExhaustionEvent.objects.count(), 2)


class ExhaustionWorkflowTests(TransactionTestCase):
    # Reuse the fictional incremental fixture without inheriting its test suite.
    for _name in ("setUp", "clean_queue", "configured_query", "reference", "changed", "start_query",
                  "page", "observe", "resource", "price", "context", "respond", "attempt"):
        locals()[_name] = getattr(incremental.IncrementalTests, _name)
    del _name

    def test_workflow_wait_is_durable_and_repeated_checks_do_not_send(self):
        MonthlyBudget.objects.update(limit_usd=0)
        self.observe(self.changed())
        attempt = self.attempt()
        for _ in range(3):
            self.assertEqual(execute_attempt(attempt_id=attempt.pk).reason, "budget_unavailable")
        attempt.refresh_from_db()
        self.assertEqual(attempt.status, "pending")
        wait = PendingReservation.objects.get()
        self.assertEqual((wait.work_id, wait.attempt_number), (attempt.job_id, attempt.number))
        self.assertEqual(BudgetExhaustionEvent.objects.count(), 1)
        self.assertEqual(self.calls, [])
        self.assertFalse(LedgerAttempt.objects.exists())
