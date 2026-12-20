"""A06 from real page persistence, PostgreSQL queue and fictional Responses."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from io import StringIO
import json
import logging
from threading import Barrier, Event
from time import monotonic
from unittest.mock import patch
from uuid import uuid4

import httpx
import psycopg
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, connection, connections, transaction
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from procrastinate.contrib.django import app
from procrastinate.contrib.django.models import ProcrastinateJob

from analysis.batches import BatchConditions, decide_batch, request_batch
from analysis.dispatch import dispatch_incremental_version, reprocess_job
from analysis.estimates import EstimateItem, estimate_batch
from analysis.evidence import EVIDENCE_POLICY_VERSION, EvidencePermit, RedactionPlan
from analysis.incremental import latest_version, version_key
from analysis.models import (AnalysisAttempt, AnalysisJob, Assessment, AssessmentReview, BatchDecision,
                             BudgetPeriod, IncrementalVersion, InitialBatch, LedgerAttempt,
                             LedgerMovement, MonthlyBudget)
from analysis.pricing import PriceConcept
from analysis.prompts import PROMPT_VERSION
from analysis.schema import ASSESSMENT_SCHEMA_VERSION
from analysis.test_assessments import indexed_coverage, result
from analysis.test_estimates import rate, workload
from analysis.workflow import ExecutionContext, execute_attempt
from companies.models import Company, CompanyQuery, Source
from content.models import DownloadAttempt, PermissionEvent
from inventory.connectors.contracts import NormalizedReference, PageCoverage, PageRequest, PageResult, StorageLocation
from inventory.models import Observation, Provenance, ResourceChange, SearchCoverage, SearchRunStatus
from inventory.persistence import persist_page


MODEL = "fictional-incremental-1"
TASK = "analysis.deliver_analysis"


class IncrementalTests(TransactionTestCase):
    def setUp(self):
        self.queue_baseline = set(ProcrastinateJob.objects.values_list("pk", flat=True))
        self.addCleanup(self.clean_queue)
        self.company = Company.objects.create(name="Fictional Orchard")
        self.source = self.company.sources.create(source=Source.GITHUB, enabled=True)
        self.configured_query(self.source)
        self.priced_at = timezone.now() - timedelta(minutes=1)
        self.baseline_at = timezone.now() - timedelta(days=2)
        self.rates = tuple(replace(rate(concept, amount), model=MODEL,
                                  effective_from=self.priced_at - timedelta(days=1),
                                  effective_until=self.priced_at + timedelta(days=30))
                           for concept, amount in ((PriceConcept.INPUT, "1000"), (PriceConcept.OUTPUT, "2000")))
        self.conditions = BatchConditions(PROMPT_VERSION, ASSESSMENT_SCHEMA_VERSION, EVIDENCE_POLICY_VERSION)
        self.load = workload(input_token_cap=16000, output_token_cap=1000)
        MonthlyBudget.objects.create(limit_usd=Decimal(100))
        self.hours = self.reference("hours")
        self.contact = self.reference("contact")
        self.visits = self.reference("visits")
        self.observe(self.hours, self.contact, at=self.baseline_at)
        self.calls = []
        self.factory_calls = []
        self.denied = set()
        self.unknown_usage = False
        self.estimate_transform = lambda estimate: estimate
        self.override = override_settings(ANALYSIS_EXECUTION_CONTEXT=self.context)
        self.override.enable()
        self.addCleanup(self.override.disable)

    def clean_queue(self):
        created = list(set(ProcrastinateJob.objects.values_list("pk", flat=True)) - self.queue_baseline)
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM procrastinate_jobs WHERE id = ANY(%s)", [created])

    def configured_query(self, source):
        return source.queries.create(kind=CompanyQuery.Kind.LITERAL, original_text="fictional", enabled=True)

    def reference(self, name):
        return NormalizedReference(
            name=f"Fictional confidential {name} sheet",
            storage=StorageLocation(storage_type="aws", bucket="fixture", path=f"{name}.txt"),
            modified_at=self.baseline_at - timedelta(days=5), size_bytes=100,
            url=f"https://example.test/{name}.txt", provider_id=f"fixture-{name}",
            attribution_evidence=("Fictional company association",),
        )

    def changed(self, version=2):
        return replace(self.contact, size_bytes=100 + version,
                       modified_at=self.contact.modified_at + timedelta(days=version))

    def start_query(self, source=None, run=None):
        source = source or self.source
        run = run or source.search_runs.create(status=SearchRunStatus.RUNNING)
        configured = source.queries.exclude(pk__in=run.queries.values_list("company_query_id", flat=True)).first()
        if configured is None:
            configured = source.queries.create(kind=CompanyQuery.Kind.LITERAL, enabled=True,
                                                original_text=f"fictional alternative {run.queries.count()}")
        query = run.queries.create(company_query=configured, kind=configured.kind,
                                   original_text=configured.original_text, effective_query=configured.original_text,
                                   position=0)
        return run, query

    def page(self, query, references):
        return PageResult(request=PageRequest(source_id=query.search_run.company_source.source,
                                             effective_query=query.effective_query, position=0),
                          coverage=PageCoverage.COMPLETE, references=tuple(references))

    def observe(self, *references, at=None, source=None, finish=True):
        run, query = self.start_query(source)
        self.assertTrue(persist_page(query.pk, self.page(query, references), expected_pages_processed=0,
                                     observed_at=at or timezone.now()))
        if finish:
            run.status, run.coverage = SearchRunStatus.COMPLETED, SearchCoverage.COMPLETE
            run.save(update_fields=["status", "coverage"])
        return run, query

    def resource(self, name, source=None):
        return (source or self.source).resources.get(path=f"{name}.txt")

    def price(self, targets):
        return estimate_batch(company_id=self.company.pk, model=MODEL,
                              items=tuple(EstimateItem(t.resource_id, t.observation_id, self.load) for t in targets),
                              rates=self.rates, at=self.priced_at)

    def initial(self):
        versions = list(IncrementalVersion.objects.filter(resource__company_source=self.source))
        batch = request_batch(company_source_id=self.source.pk, estimate=self.price(versions),
                              conditions=self.conditions, request_id=uuid4())
        decide_batch(batch_id=batch.pk, company_id=self.company.pk, action="accepted")
        for attempt in AnalysisAttempt.objects.filter(job__member__batch=batch):
            self.assertEqual(execute_attempt(attempt_id=attempt.pk).status, "completed")
        return batch

    def context(self, *, attempt_id):
        self.factory_calls.append(attempt_id)
        attempt = AnalysisAttempt.objects.select_related("job__member", "job__incremental_version").get(pk=attempt_id)
        target = attempt.job.target
        provenance = Provenance.objects.get(observation_id=target.observation_id)
        version = version_key(target.observation)
        return ExecutionContext(
            permit=EvidencePermit(self.company.pk, target.resource_id, target.observation_id, provenance.pk,
                                  timezone.now() + timedelta(minutes=10),
                                  lambda: target.resource_id not in self.denied,
                                  ai_allowed=target.resource_id not in self.denied),
            redaction=RedactionPlan(entities_reviewed=True), evidence_version=version,
            current_version=lambda: latest_version(target.resource_id).evidence_version,
            count_input_tokens=lambda body: 1000, token="fictional-key",
            retention_verified=True,
            transport=httpx.MockTransport(lambda request: self.respond(request, attempt, target, version)),
            incremental_estimate=(self.estimate_transform(self.price((target,)))
                                  if attempt.job.incremental_version_id is not None else None),
        )

    def respond(self, request, attempt, target, version):
        self.assertFalse(connection.in_atomic_block)
        # A separate PostgreSQL session observes reservation and send marker.
        with psycopg.connect(**connection.get_connection_params(), autocommit=True) as observer:
            state = observer.execute("SELECT status FROM analysis_analysisattempt WHERE id=%s", [attempt.pk]).fetchone()[0]
            reserved = observer.execute(
                "SELECT count(*) FROM analysis_ledgermovement m JOIN analysis_ledgerattempt l ON l.id=m.attempt_id "
                "WHERE l.work_id=%s AND l.attempt_number=%s AND m.kind='reservation'",
                [attempt.job_id, attempt.number],
            ).fetchone()[0]
            self.assertEqual((state, reserved), ("uncertain", 2))
        body = json.loads(request.content)
        self.assertEqual((body["store"], body["tools"], body["tool_choice"]), (False, [], "none"))
        self.calls.append((target.resource_id, version))
        return httpx.Response(200, json={
            "model": MODEL, "status": "completed",
            "output": [{"type": "message", "role": "assistant", "status": "completed",
                        "content": [{"type": "output_text", "text": json.dumps(result())}]}],
            "usage": (None if self.unknown_usage else {"input_tokens": 1000, "output_tokens": 500,
                      "total_tokens": 1500, "input_tokens_details": {"cached_tokens": 0}}),
        })

    def attempt(self, name="contact", source=None):
        version = latest_version(self.resource(name, source).pk)
        return version.analysis_job.attempts.latest("number")

    def assert_no_spending(self):
        self.assertEqual((len(self.calls), LedgerAttempt.objects.count(), LedgerMovement.objects.count()), (0, 0, 0))
        self.assertFalse(DownloadAttempt.objects.exists())
        self.assertFalse(PermissionEvent.objects.exists())

    def test_a06_cycle_repeat_and_eligible_new_item_preserve_v1_review(self):
        batch = self.initial()
        frozen = (batch.estimate, batch.conditions, list(batch.members.values_list("resource_id", "observation_id")))
        old = Assessment.objects.get(resource=self.resource("contact"))
        review = AssessmentReview.objects.create(
            assessment=old, reviewer=get_user_model().objects.create_user(username="fictional-owner"),
            state="in_review", reason="Check fictional publication context.",
        )
        before_jobs, before_calls = AnalysisJob.objects.count(), len(self.calls)
        run, query = self.observe(self.hours, self.changed(), self.visits)
        self.assertEqual(AnalysisJob.objects.count() - before_jobs, 2)
        self.assertCountEqual(run.resource_changes.values_list("kind", flat=True), ["repeat", "relevant_change", "new"])
        call_command("procrastinate", "worker", "--one-shot", "--queues=analysis")
        self.assertEqual(len(self.calls) - before_calls, 2)
        contact = Assessment.objects.filter(resource=self.resource("contact")).latest("pk")
        visits = Assessment.objects.get(resource=self.resource("visits"))
        self.assertEqual(contact.observation.search_run_query_id, query.pk)
        self.assertEqual(visits.observation.search_run_query_id, query.pk)
        for assessment in (contact, visits):
            self.assertEqual(assessment.provenance.observation_id, assessment.observation_id)
            self.assertEqual((assessment.model, assessment.prompt_version, assessment.schema_version),
                             (MODEL, PROMPT_VERSION, ASSESSMENT_SCHEMA_VERSION))
            self.assertEqual(assessment.assessed_at.utcoffset(), timedelta(0))
            self.assertTrue(assessment.coverage["limitations"])
            self.assertEqual(assessment.review_state, "pending")
        self.observe(self.hours, self.changed(), self.visits)
        execute_attempt(attempt_id=self.attempt().pk)
        self.assertEqual(AnalysisJob.objects.count() - before_jobs, 2)
        self.assertEqual(Assessment.objects.count(), 4)
        self.assertEqual(len(self.calls) - before_calls, 2)
        self.assertEqual(Assessment.objects.filter(resource=self.resource("hours")).count(), 1)
        self.assertEqual(AssessmentReview.objects.get(pk=review.pk).assessment_id, old.pk)
        self.assertEqual(Assessment.objects.get(pk=old.pk).review_state, "in_review")
        batch.refresh_from_db()
        self.assertEqual((batch.estimate, batch.conditions, list(batch.members.values_list("resource_id", "observation_id"))), frozen)

    def test_poll_time_and_modification_date_alone_create_zero_jobs(self):
        self.observe(self.hours, self.contact)
        self.observe(replace(self.contact, modified_at=self.contact.modified_at + timedelta(days=1)))
        self.assertFalse(AnalysisJob.objects.exists())
        self.assertEqual(IncrementalVersion.objects.count(), 2)
        self.assertCountEqual(ResourceChange.objects.values_list("kind", flat=True),
                              ["baseline", "baseline", "repeat", "repeat", "insufficient_evidence"])
        self.assert_no_spending()

    def test_pending_permission_does_not_block_other_resource_and_is_revalidated(self):
        self.observe(self.changed(), self.visits)
        visits = self.attempt("visits")
        self.denied.add(self.resource("visits").pk)
        self.assertEqual(execute_attempt(attempt_id=visits.pk).reason, "permission_unavailable")
        self.assertFalse(LedgerAttempt.objects.filter(work_id=visits.job_id).exists())
        self.assertEqual(execute_attempt(attempt_id=self.attempt().pk).status, "completed")
        self.assertEqual(len(self.calls), 1)
        self.denied.clear()
        self.assertEqual(execute_attempt(attempt_id=visits.pk).status, "completed")
        self.assertEqual(execute_attempt(attempt_id=visits.pk).status, "completed")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(Assessment.objects.filter(resource=self.resource("visits")).count(), 1)

    def test_events_during_permission_wait_resume_only_latest_and_keep_uninspected_version(self):
        self.observe(self.changed(2))
        previous = self.attempt()
        v2 = previous.job.incremental_version
        self.denied.add(self.resource("contact").pk)
        execute_attempt(attempt_id=previous.pk)
        self.observe(self.changed(3))
        latest = self.attempt()
        v2.refresh_from_db()
        self.assertEqual(v2.pending_reason, "superseded_uninspected")
        self.factory_calls.clear()
        self.assertEqual(execute_attempt(attempt_id=previous.pk).reason, "permission_unavailable")
        self.assertEqual(self.factory_calls, [latest.pk])
        self.assert_no_spending()
        self.denied.clear()
        self.assertEqual(execute_attempt(attempt_id=previous.pk).status, "completed")
        execute_attempt(attempt_id=latest.pk)
        self.assertEqual(self.calls, [(self.resource("contact").pk, latest.job.incremental_version.evidence_version)])
        self.assertFalse(Assessment.objects.filter(evidence_version=v2.evidence_version).exists())
        self.assertEqual(v2.changes.count(), 1)
        self.assertEqual(Observation.objects.filter(resource=self.resource("contact")).count(), 3)

    def test_events_during_budget_wait_use_fresh_latest_estimate_and_budget(self):
        MonthlyBudget.objects.update(limit_usd=Decimal(0))
        self.observe(self.changed(2))
        previous = self.attempt()
        self.assertEqual(execute_attempt(attempt_id=previous.pk).reason, "budget_unavailable")
        self.assert_no_spending()
        self.observe(self.changed(3))
        BudgetPeriod.objects.update(limit_usd=Decimal(100))
        self.priced_at += timedelta(seconds=1)
        self.assertEqual(execute_attempt(attempt_id=previous.pk).status, "completed")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(Assessment.objects.get().observation_id, self.attempt().job.target.observation_id)
        previous.job.incremental_version.refresh_from_db()
        self.assertEqual(previous.job.incremental_version.estimate, {})

    def test_pending_initial_member_routes_to_latest_without_editing_frozen_membership(self):
        versions = list(IncrementalVersion.objects.all())
        batch = request_batch(company_source_id=self.source.pk, estimate=self.price(versions),
                              conditions=self.conditions, request_id=uuid4())
        decide_batch(batch_id=batch.pk, company_id=self.company.pk, action="accepted")
        old = AnalysisAttempt.objects.get(job__member__resource=self.resource("contact"))
        observation_id = old.job.member.observation_id
        self.observe(self.changed())
        self.assertEqual(execute_attempt(attempt_id=old.pk).status, "completed")
        self.assertEqual(len(self.calls), 1)
        self.assertNotEqual(Assessment.objects.get().observation_id, observation_id)
        old.job.member.refresh_from_db()
        self.assertEqual(old.job.member.observation_id, observation_id)

    def test_new_source_partial_history_requires_its_own_initial_batch(self):
        self.initial()
        jobs, calls = AnalysisJob.objects.count(), len(self.calls)
        source = self.company.sources.create(source=Source.GITLAB, enabled=True)
        self.configured_query(source)
        run, _ = self.observe(self.contact, source=source, finish=False)
        run.status, run.coverage = SearchRunStatus.COMPLETED, SearchCoverage.PARTIAL
        run.save(update_fields=["status", "coverage"])
        self.observe(self.contact, self.visits, source=source)
        versions = list(IncrementalVersion.objects.filter(resource__company_source=source))
        self.assertTrue(all(not v.incremental and v.pending_reason == "initial_batch_required" for v in versions))
        self.assertEqual((AnalysisJob.objects.count(), len(self.calls)), (jobs, calls))
        batch = request_batch(company_source_id=source.pk, estimate=self.price(versions),
                              conditions=self.conditions, request_id=uuid4())
        self.assertEqual((batch.version, batch.status), (1, "pending"))
        self.assertFalse(BatchDecision.objects.filter(batch=batch).exists())
        decide_batch(batch_id=batch.pk, company_id=self.company.pk, action="rejected")
        self.assertEqual(AnalysisJob.objects.count(), jobs)
        renewed = request_batch(company_source_id=source.pk, estimate=self.price(versions),
                                conditions=self.conditions, request_id=uuid4(), previous_id=batch.pk)
        decide_batch(batch_id=renewed.pk, company_id=self.company.pk, action="accepted")
        self.assertEqual(AnalysisJob.objects.filter(member__batch=renewed).count(), 2)
        self.observe(self.hours, source=source)
        self.assertIsNotNone(self.attempt("hours", source).job.incremental_version_id)
        self.assertEqual(InitialBatch.objects.get(pk=batch.pk).status, "rejected")
        self.assertEqual(len(self.calls), calls)

    def test_completed_empty_source_baseline_allows_incremental_new_item(self):
        source = self.company.sources.create(source=Source.GITLAB, enabled=True)
        self.configured_query(source)
        run = source.search_runs.create(status=SearchRunStatus.COMPLETED, coverage=SearchCoverage.EMPTY)
        self.observe(self.visits, source=source)
        version = latest_version(self.resource("visits", source).pk)
        self.assertTrue(version.incremental)
        self.assertEqual(version.changes.get().kind, "new")
        self.assertGreater(version.changes.get().search_run_id, run.pk)
        self.assertEqual(execute_attempt(attempt_id=version.analysis_job.attempts.get().pk).status, "completed")

    def test_enqueue_failure_rolls_back_inventory_version_queue_and_cursor_then_retries_once(self):
        run, query = self.start_query()
        page = self.page(query, (self.changed(),))
        before = (Observation.objects.count(), Provenance.objects.count(), ResourceChange.objects.count(),
                  IncrementalVersion.objects.count(), ProcrastinateJob.objects.count())
        task = app.tasks[TASK]
        original = task.defer
        with psycopg.connect(**connection.get_connection_params(), autocommit=True) as observer:
            def fail(**kwargs):
                original(**kwargs)
                self.assertEqual(observer.execute("SELECT count(*) FROM analysis_analysisjob").fetchone()[0], 0)
                self.assertEqual(observer.execute("SELECT pages_processed FROM inventory_searchrunquery WHERE id=%s",
                                                 [query.pk]).fetchone()[0], 0)
                raise RuntimeError("Fictional queue failure")
            with patch.object(task, "defer", side_effect=fail), self.assertRaises(RuntimeError):
                persist_page(query.pk, page, expected_pages_processed=0)
        query.refresh_from_db()
        self.assertEqual(query.pages_processed, 0)
        self.assertEqual((Observation.objects.count(), Provenance.objects.count(), ResourceChange.objects.count(),
                          IncrementalVersion.objects.count(), ProcrastinateJob.objects.count()), before)
        self.assertTrue(persist_page(query.pk, page, expected_pages_processed=0))
        self.assertFalse(persist_page(query.pk, page, expected_pages_processed=0))
        self.assertEqual((AnalysisJob.objects.count(), AnalysisAttempt.objects.count()), (1, 1))

    def test_concurrent_queries_share_one_event_version_job_and_identifier_only_queue(self):
        run, first = self.start_query()
        _, second = self.start_query(run=run)
        barrier = Barrier(3, timeout=10)
        pids = [None, None]
        def persist(index, query):
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '10s'")
                    cursor.execute("SELECT pg_backend_pid()")
                    pids[index] = cursor.fetchone()[0]
                barrier.wait()
                return persist_page(query.pk, self.page(query, (self.changed(),)), expected_pages_processed=0)
            finally:
                connections.close_all()
        with psycopg.connect(**connection.get_connection_params(), autocommit=True) as observer:
            with ThreadPoolExecutor(max_workers=2) as pool:
                with transaction.atomic():
                    type(self.source).objects.select_for_update().get(pk=self.source.pk)
                    futures = [pool.submit(persist, index, query) for index, query in enumerate((first, second))]
                    barrier.wait()
                    deadline = monotonic() + 5
                    while monotonic() < deadline:
                        if all(observer.execute("SELECT pg_blocking_pids(%s)", [pid]).fetchone()[0] for pid in pids):
                            break
                        Event().wait(0.01)
                    else:
                        self.fail("Both page transactions must contend on the source lock.")
                self.assertEqual([future.result(timeout=15) for future in futures], [True, True])
        self.assertEqual(len(set(pids)), 2)
        self.assertEqual(run.resource_changes.count(), 1)
        self.assertEqual(Observation.objects.filter(search_run_query__search_run=run).count(), 2)
        self.assertEqual((AnalysisJob.objects.count(), AnalysisAttempt.objects.count()), (1, 1))
        attempt = self.attempt()
        self.assertEqual(ProcrastinateJob.objects.get(pk=attempt.queue_id).args, {"attempt_id": attempt.pk})
        self.assert_no_spending()

    def test_simultaneous_deliveries_create_one_reservation_charge_and_assessment(self):
        self.observe(self.changed())
        attempt = self.attempt()
        barrier = Barrier(2, timeout=10)
        def deliver():
            try:
                barrier.wait()
                return execute_attempt(attempt_id=attempt.pk).status
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(deliver) for _ in range(2)]
            self.assertEqual([future.result(timeout=20) for future in futures], ["completed", "completed"])
        self.assertEqual((len(self.calls), LedgerAttempt.objects.count(), Assessment.objects.count()), (1, 1, 1))
        self.assertEqual(LedgerMovement.objects.filter(concept="ai", kind="charge").count(), 1)

    def test_new_storage_and_logs_exclude_input_text_and_credentials(self):
        secret = "fictional-incremental-input-secret"
        name = f"Fictional confidential contact sheet\npassword={secret}"
        self.observe(replace(self.changed(), name=name))
        log = StringIO()
        handler = logging.StreamHandler(log)
        logging.getLogger().addHandler(handler)
        try:
            self.assertEqual(execute_attempt(attempt_id=self.attempt().pk).status, "completed")
        finally:
            logging.getLogger().removeHandler(handler)
        with connection.cursor() as cursor:
            for table in ("analysis_incrementalversion", "analysis_incrementalversion_changes",
                          "analysis_analysisjob", "analysis_analysisattempt", "analysis_assessment", "procrastinate_jobs"):
                cursor.execute(f"SELECT row_to_json(row)::text FROM {table} row")
                stored = "\n".join(record[0] for record in cursor.fetchall())
                for forbidden in (secret, name, "fictional-key"):
                    self.assertNotIn(forbidden, stored)
                    self.assertNotIn(forbidden, log.getvalue())

    def test_latest_checks_prevent_send_when_new_event_arrives_after_context_creation(self):
        self.observe(self.changed(2))
        previous = self.attempt()
        original = self.context
        def change_during_preflight(**kwargs):
            context = original(**kwargs)
            self.observe(self.changed(3))
            return context
        with override_settings(ANALYSIS_EXECUTION_CONTEXT=change_during_preflight):
            self.assertEqual(execute_attempt(attempt_id=previous.pk).reason, "version_superseded")
        self.assert_no_spending()
        self.assertEqual(execute_attempt(attempt_id=previous.pk).status, "completed")
        self.assertEqual(len(self.calls), 1)

    def test_unknown_earlier_send_blocks_spending_for_later_version(self):
        self.observe(self.changed(2))
        previous = self.attempt()
        self.unknown_usage = True
        self.assertEqual(execute_attempt(attempt_id=previous.pk).status, "uncertain")
        self.observe(self.changed(3))
        latest = self.attempt()
        self.assertEqual(execute_attempt(attempt_id=latest.pk).reason, "reconciliation_required")
        self.assertFalse(LedgerAttempt.objects.filter(work_id=latest.job_id).exists())
        self.assertEqual(len(self.calls), 1)

    def test_forged_cross_resource_estimate_and_missing_terms_do_not_spend(self):
        self.observe(self.changed())
        attempt = self.attempt()
        other = IncrementalVersion.objects.get(resource=self.resource("hours"))
        self.estimate_transform = lambda estimate: self.price((other,))
        self.assertEqual(execute_attempt(attempt_id=attempt.pk).reason, "estimate_changed")
        self.assert_no_spending()
        self.estimate_transform = lambda estimate: None
        self.assertEqual(execute_attempt(attempt_id=attempt.pk).reason, "incremental_terms_unavailable")
        self.assert_no_spending()

    @override_settings(ANALYSIS_EXECUTION_CONTEXT=None)
    def test_default_delivery_stays_pending_without_evidence_or_spending(self):
        self.observe(self.changed())
        attempt = self.attempt()
        with override_settings(ANALYSIS_EXECUTION_CONTEXT=None):
            self.assertEqual(execute_attempt(attempt_id=attempt.pk).reason, "execution_unconfigured")
        attempt.refresh_from_db()
        self.assertIsNotNone(attempt.delivered_at)
        self.assertEqual(IncrementalVersion.objects.get(pk=attempt.job.incremental_version_id).pending_reason,
                         "execution_unconfigured")
        self.assert_no_spending()

    def test_explicit_reprocessing_uses_a_new_attempt_without_duplicate_automatic_assessment(self):
        self.observe(self.changed())
        first = self.attempt()
        execute_attempt(attempt_id=first.pk)
        request = uuid4()
        second = reprocess_job(job_id=first.job_id, company_id=self.company.pk, request_id=request)
        self.assertEqual(reprocess_job(job_id=first.job_id, company_id=self.company.pk, request_id=request).pk, second.pk)
        self.assertEqual(execute_attempt(attempt_id=second.pk).status, "completed")
        self.assertEqual(Assessment.objects.filter(automatic=True).count(), 1)
        self.assertEqual(Assessment.objects.filter(automatic=False).count(), 1)
        self.assertEqual((first.number, second.number, second.job_id), (1, 2, first.job_id))

    def test_explicit_initial_reprocessing_does_not_silently_change_its_target(self):
        self.initial()
        job = AnalysisJob.objects.get(member__resource=self.resource("contact"))
        explicit = reprocess_job(job_id=job.pk, company_id=self.company.pk, request_id=uuid4())
        self.observe(self.changed())
        calls = len(self.calls)
        self.assertEqual(execute_attempt(attempt_id=explicit.pk).reason, "version_superseded")
        self.assertEqual(len(self.calls), calls)
        self.assertFalse(LedgerAttempt.objects.filter(work_id=job.pk, attempt_number=2).exists())

    def test_disabled_source_and_separate_queue_database_cannot_dispatch(self):
        self.source.enabled = False
        self.source.save(update_fields=["enabled"])
        self.observe(self.changed())
        version = latest_version(self.resource("contact").pk)
        self.assertIsNone(dispatch_incremental_version(version_id=version.pk))
        self.assertFalse(AnalysisJob.objects.exists())
        self.source.enabled = True
        self.source.save(update_fields=["enabled"])
        from django.core.exceptions import ImproperlyConfigured
        with override_settings(PROCRASTINATE_DATABASE_ALIAS="other"), self.assertRaises(ImproperlyConfigured):
            dispatch_incremental_version(version_id=version.pk)
        self.assert_no_spending()

    def test_source_disabled_after_queueing_cannot_spend(self):
        self.observe(self.changed())
        attempt = self.attempt()
        self.source.enabled = False
        self.source.save(update_fields=["enabled"])
        self.assertEqual(execute_attempt(attempt_id=attempt.pk).reason, "source_disabled")
        self.assert_no_spending()

    def test_initial_history_reason_clears_after_accepted_assessment(self):
        self.initial()
        self.assertFalse(IncrementalVersion.objects.exclude(pending_reason="").exists())

    def test_database_target_guards_and_version_provenance_are_preserved(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            AnalysisJob.objects.create()
        version = IncrementalVersion.objects.first()
        version.observation = IncrementalVersion.objects.exclude(pk=version.pk).get().observation
        with self.assertRaises(ValidationError):
            version.save()
        with self.assertRaises(ValidationError):
            IncrementalVersion.objects.create(resource=version.resource, observation=version.observation,
                                               evidence_version="fictional", incremental=True)
        batch = self.initial()
        with self.assertRaises(IntegrityError), transaction.atomic():
            AnalysisJob.objects.create(member=batch.members.first(), incremental_version=version)

    def test_reverted_known_version_reuses_automatic_work_and_keeps_each_change_event(self):
        self.observe(self.changed(2))
        first = self.attempt()
        execute_attempt(attempt_id=first.pk)
        self.observe(self.changed(3))
        execute_attempt(attempt_id=self.attempt().pk)
        self.observe(self.changed(2))
        reverted = self.attempt()
        self.assertEqual(reverted.pk, first.pk)
        execute_attempt(attempt_id=reverted.pk)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(Assessment.objects.count(), 2)
        self.assertEqual(first.job.incremental_version.changes.count(), 2)
