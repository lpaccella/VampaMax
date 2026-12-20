"""Simulated OCR billing, real committed ledger and unchanged local read bridge."""

from contextlib import asynccontextmanager
from dataclasses import fields, replace
from datetime import timedelta
from decimal import Decimal
from io import StringIO
import json
import logging
from unittest.mock import patch
from uuid import uuid4

import httpx
import psycopg
from django.core.management import call_command
from django.db import connection
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.utils import timezone
from procrastinate.contrib.django import app
from procrastinate.contrib.django.models import ProcrastinateJob

from analysis import budget
from analysis.batches import BatchConditions
from analysis.evidence import EVIDENCE_POLICY_VERSION, EvidencePermit, RedactionPlan
from analysis.estimates import QuantityRange, estimate_batch
from analysis.models import AnalysisAttempt, AnalysisJob, Assessment, LedgerAttempt, LedgerMovement, MonthlyBudget
from analysis.pricing import OCRUsage, PriceConcept, price_ocr_usage
from analysis.prompts import PROMPT_VERSION
from analysis.schema import ASSESSMENT_SCHEMA_VERSION
from analysis.test_assessments import result
from analysis.test_batches import BatchFixtures
from analysis.test_estimates import AT, rate, workload
from analysis.workflow import ExecutionContext, execute_attempt
from content import services
from content.models import DownloadAttempt
from content.pages import PageScope
from content.processing import DocumentInfo, OCRChargeRequest, billable_ocr_pages
from content.test_workflow import LocalBody
from inventory.models import Provenance

MODEL = "fictional-model-1"
OCR_MODEL = "fictional-ocr-1"
SECRET = "fictional-ocr-private-marker"


class OCRPricingTests(SimpleTestCase):
    def test_usage_requires_matching_rate_model_and_bounded_page_count(self):
        price = replace(rate(PriceConcept.OCR, "1"), model=OCR_MODEL)
        self.assertEqual(price_ocr_usage(OCRUsage(OCR_MODEL, 1), rate=price, model=OCR_MODEL,
                                        requested_pages=1), Decimal(1))
        for usage in (OCRUsage(OCR_MODEL, True), OCRUsage(OCR_MODEL, -1), OCRUsage(OCR_MODEL, 2),
                      OCRUsage("other-model", 1), OCRUsage(OCR_MODEL, None, "possibly_sent")):
            with self.subTest(usage=usage), self.assertRaises(ValueError):
                price_ocr_usage(usage, rate=price, model=OCR_MODEL, requested_pages=1)

    def test_page_selection_blocks_unselected_pages_and_disabled_ocr(self):
        coverage = {"basis": "content", "details_truncated": False,
                    "pages": [{"number": 1, "method": "ocr"}, {"number": 2, "method": "native"}]}
        self.assertEqual(billable_ocr_pages(coverage, PageScope(((1, 2),), True), maximum_pages=1), (1,))
        self.assertEqual(billable_ocr_pages(coverage, PageScope(((1, 2),), False), maximum_pages=1), ())
        for scope, maximum in ((PageScope(((2, 2),), True), 1), (PageScope(((1, 2),), True), 0)):
            with self.assertRaises(ValueError):
                billable_ocr_pages(coverage, scope, maximum_pages=maximum)


class OCRBudgetTests(BatchFixtures, TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.baseline = set(ProcrastinateJob.objects.values_list("pk", flat=True))
        self.addCleanup(self.clean_queue)
        MonthlyBudget.objects.create(limit_usd=Decimal(10))
        self.contexts = {}
        self.override = override_settings(ANALYSIS_EXECUTION_CONTEXT=lambda attempt_id: self.contexts[attempt_id])
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.allowed = True
        self.selected = (1,)
        self.ocr_pages = {1}
        self.page_count = 1
        self.page_reads, self.external_calls, self.ai_calls = [], [], []
        self.reply = OCRUsage(OCR_MODEL, 1)
        self.ocr_error = self.ai_error = None
        self.log = StringIO()
        handler = logging.StreamHandler(self.log)
        logging.getLogger().addHandler(handler)
        self.addCleanup(logging.getLogger().removeHandler, handler)

    def clean_queue(self):
        created = list(set(ProcrastinateJob.objects.values_list("pk", flat=True)) - self.baseline)
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM procrastinate_jobs WHERE id = ANY(%s)", [created])

    def prepare(self, *, mode="billable", page_cap=1, allow_ocr=True, ocr_rate="1"):
        first = replace(self.items[0], workload=workload())
        second = replace(self.items[1], workload=workload(
            output=QuantityRange(250, 250), output_token_cap=250, ocr_mode=mode,
            ocr_pages=QuantityRange(1, 1), ocr_page_cap=page_cap,
            ocr_model=OCR_MODEL if mode == "billable" else None))
        self.estimate = estimate_batch(company_id=self.company.pk, model=MODEL,
            items=(first, second, self.items[2]), at=AT,
            rates=(replace(rate(PriceConcept.INPUT, "1000"), model=MODEL),
                   replace(rate(PriceConcept.OUTPUT, "2000"), model=MODEL),
                   replace(rate(PriceConcept.OCR, ocr_rate), model=OCR_MODEL)))
        self.ocr_maximum = self.estimate.eligible[1].maximum_ocr_usd
        self.batch = self.request(conditions=BatchConditions(PROMPT_VERSION, ASSESSMENT_SCHEMA_VERSION,
                                                            EVIDENCE_POLICY_VERSION))
        self.decide(self.batch)
        jobs = list(AnalysisJob.objects.order_by("member__position"))
        self.native_attempt, self.ocr_attempt = [job.attempts.get() for job in jobs]
        for attempt in (self.native_attempt, self.ocr_attempt):
            member = attempt.job.member
            provenance = Provenance.objects.get(observation_id=member.observation_id)
            observation = provenance.observation
            observation.name = "Fictional company publication needs manual review."
            observation.save(update_fields=["name"])
            context = ExecutionContext(
                permit=EvidencePermit(self.company.pk, member.resource_id, member.observation_id, provenance.pk,
                    timezone.now() + timedelta(minutes=5), lambda: self.allowed, ai_allowed=True,
                    allowed_ranges=tuple((number, number) for number in self.selected), allow_ocr=allow_ocr),
                redaction=RedactionPlan(entities_reviewed=True), evidence_version=f"fictional-{member.resource_id}-1",
                current_version=lambda resource_id=member.resource_id: f"fictional-{resource_id}-1",
                count_input_tokens=lambda body: 1000, token="fake-analysis-key",
                transport=httpx.MockTransport(lambda request, item=attempt: self.ai_provider(request, item)),
                retention_verified=True, simulate_ocr=self.simulate_ocr,
            )
            self.contexts[attempt.pk] = context
        member = self.ocr_attempt.job.member
        self.provenance = Provenance.objects.get(observation_id=member.observation_id)
        self.provenance.url = "https://github.com/fictional/records/blob/main/guide.pdf"
        self.provenance.save(update_fields=["url"])
        item = services.request_content(company=self.company, resource=member.resource,
                                        provenance=self.provenance, reason="Review fictional selected pages.")
        self.download = item.downloads.get()
        services.decide_content_permission(company_id=self.company.pk, request_id=item.pk,
                                          action="standing", decision_id=uuid4())
        async def read_content(request):
            await services.process_delivery(company_id=self.company.pk, attempt_id=self.download.pk, evidence=request)
        self.contexts[self.ocr_attempt.pk] = replace(self.contexts[self.ocr_attempt.pk], read_evidence=read_content)

    @asynccontextmanager
    async def open_download(self, url, *, authorize_contact, deadline):
        self.assertTrue(await authorize_contact(url))
        yield LocalBody(b"Fictional temporary bytes for selected pages")

    @asynccontextmanager
    async def inspect_response(self, response, *, attempt_id):
        parent = self
        class Staged:
            info = DocumentInfo("pdf", parent.page_count, "ready")
            async def read_evidence(staged, scope, consume):
                numbers = tuple(scope.pages())
                parent.page_reads.append((numbers, scope.ocr_if_needed))
                text = "Fictional records need publication context and manual review. " * 20 + "\npassword=" + SECRET
                metadata = {"format": "pdf", "page_count": parent.page_count, "pages_read": len(numbers),
                    "characters": len(text) * len(numbers), "estimated_tokens": 500,
                    "partial": len(numbers) != parent.page_count, "details_truncated": False,
                    "limits": [], "cause": "complete", "pages": [
                        {"number": number, "method": "ocr" if number in parent.ocr_pages else "native",
                         "cause": "read", "quality": "normal" if number in parent.ocr_pages else None}
                        for number in numbers]}
                raw = [{"number": number, "text": text} for number in numbers]
                try:
                    await consume(metadata, raw)
                finally:
                    raw.clear()
                return metadata
        yield Staged()

    def simulate_ocr(self, request):
        self.assertIsInstance(request, OCRChargeRequest)
        self.assertEqual([field.name for field in fields(request)], ["attempt_id", "model", "pages"])
        self.assertEqual(request.model, OCR_MODEL)
        self.assertTrue(set(request.pages).issubset(self.selected))
        self.assertFalse(connection.in_atomic_block)
        # The chargeable double refuses to accept a call without the original
        # committed AI+OCR reservation and crash marker, observed independently.
        with psycopg.connect(**connection.get_connection_params(), autocommit=True) as observer:
            self.assertNotEqual(observer.info.backend_pid, connection.connection.info.backend_pid)
            rows = observer.execute("SELECT m.concept, m.kind, m.amount_usd FROM analysis_ledgermovement m "
                "JOIN analysis_ledgerattempt l ON l.id=m.attempt_id WHERE l.work_id=%s ORDER BY m.concept",
                [self.ocr_attempt.job_id]).fetchall()
            self.assertEqual(rows, [("ai", "reservation", Decimal(2)), ("ocr", "reservation", self.ocr_maximum)])
            status = observer.execute("SELECT status FROM analysis_analysisattempt WHERE id=%s",
                                      [request.attempt_id]).fetchone()[0]
            self.assertEqual(status, "uncertain")
        self.external_calls.append(request)
        if self.ocr_error:
            raise self.ocr_error(SECRET)
        return self.reply

    def ai_provider(self, request, attempt):
        self.assertFalse(connection.in_atomic_block)
        self.assertNotIn(SECRET, request.content.decode())
        self.ai_calls.append(attempt.pk)
        if self.ai_error:
            raise self.ai_error(SECRET, request=request)
        is_ocr = attempt.pk == self.ocr_attempt.pk
        payload = {"model": MODEL, "status": "completed",
            "output": [{"type": "message", "role": "assistant", "status": "completed", "content": [
                {"type": "output_text", "text": json.dumps(result())}]}],
            "usage": {"input_tokens": 1500 if is_ocr else 1000, "input_tokens_details": {"cached_tokens": 0},
                      "output_tokens": 250 if is_ocr else 500, "total_tokens": 1750 if is_ocr else 1500}}
        return httpx.Response(200, json=payload)

    def execute(self, *, worker=False, attempt=None):
        with (patch("content.downloads.open_download", self.open_download),
              patch("content.services.inspect_response", self.inspect_response)):
            if worker:
                call_command("procrastinate", "worker", "--one-shot", "--queues=analysis")
                return None
            return execute_attempt(attempt_id=(attempt or self.ocr_attempt).pk)

    def entries(self, attempt=None):
        attempt = attempt or self.ocr_attempt
        return {
            (concept, kind): amount for concept, kind, amount in LedgerMovement.objects.filter(
                attempt__work_id=attempt.job_id).values_list("concept", "kind", "amount_usd")}

    def test_a05_two_reservations_of_three_charge_two_and_three_release_one(self):
        self.prepare()
        self.assertEqual((self.estimate.estimated_cost.lower_usd, self.estimate.estimated_cost.upper_usd), (4, 6))
        self.execute(worker=True)
        self.assertEqual(len(self.external_calls), 1)
        self.assertCountEqual(self.ai_calls, [self.native_attempt.pk, self.ocr_attempt.pk])
        self.assertEqual(Assessment.objects.count(), 2)
        self.assertEqual(AnalysisAttempt.objects.filter(status="completed").count(), 2)
        self.assertEqual(AnalysisJob.objects.count(), 2)
        native, scanned = self.entries(self.native_attempt), self.entries()
        self.assertEqual(native, {("ai", "reservation"): 3, ("ocr", "reservation"): 0,
            ("ai", "charge"): 2, ("ai", "release"): 1, ("ocr", "charge"): 0, ("ocr", "release"): 0})
        self.assertEqual(scanned, {("ai", "reservation"): 2, ("ocr", "reservation"): 1,
            ("ai", "charge"): 2, ("ai", "release"): 0, ("ocr", "charge"): 1, ("ocr", "release"): 0})
        period = LedgerAttempt.objects.first().period
        self.assertEqual((period.ledger_totals().reserved_usd, period.ledger_totals().consumed_usd), (0, 5))
        self.assertEqual(period.available_usd(), 5)
        self.assertEqual(LedgerMovement.objects.count(), 12)
        self.assertEqual(DownloadAttempt.objects.count(), 1)
        before = (native, scanned)
        self.execute(worker=True)
        self.execute(attempt=self.native_attempt)
        self.execute()
        self.assertEqual((self.entries(self.native_attempt), self.entries()), before)
        self.assertEqual(len(self.external_calls), 1)
        self.assertEqual(len(self.ai_calls), 2)

    def test_local_mode_never_invokes_external_simulator_and_ocr_cost_is_zero(self):
        self.prepare(mode="local")
        self.execute()
        self.assertEqual(self.page_reads, [((1,), True)])
        self.assertEqual(self.external_calls, [])
        self.assertEqual(self.entries()[("ocr", "charge")], 0)
        self.assertEqual(self.ai_calls, [self.ocr_attempt.pk])

    def test_unselected_ocr_page_does_not_invoke_external_simulator(self):
        self.selected, self.page_count = (2,), 3
        self.prepare()
        self.execute()
        self.assertEqual(self.page_reads, [((2,), True)])
        self.assertEqual(self.external_calls, [])
        self.assertEqual(self.entries()[("ocr", "charge")], 0)
        self.assertEqual(self.entries()[("ocr", "release")], 1)

    def test_missing_ocr_permission_prevents_both_simulator_and_analysis(self):
        self.prepare(allow_ocr=False)
        self.execute()
        self.assertEqual(self.page_reads, [])
        self.assertEqual(self.external_calls, [])
        self.assertEqual(self.ai_calls, [])
        self.assertFalse(LedgerMovement.objects.exists())

    def test_large_document_without_page_decision_has_no_ocr_charge(self):
        self.page_count = 10
        self.prepare()
        self.execute()
        self.assertEqual(self.page_reads, [])
        self.assertEqual(self.external_calls, [])
        self.assertEqual(self.ai_calls, [])
        self.assertFalse(LedgerMovement.objects.exists())

    def test_insufficient_combined_budget_prevents_every_chargeable_operation(self):
        self.prepare()
        MonthlyBudget.objects.update(limit_usd=Decimal("2.999999"))
        self.execute()
        self.assertEqual(self.external_calls, [])
        self.assertEqual(self.ai_calls, [])
        self.assertFalse(LedgerMovement.objects.exists())

    def test_revocation_after_reservation_releases_without_simulator(self):
        self.prepare()
        original = budget.reserve
        def revoke(**kwargs):
            value = original(**kwargs)
            self.allowed = False
            return value
        with patch("analysis.budget.reserve", side_effect=revoke):
            self.execute()
        self.assertEqual(self.external_calls, [])
        self.assertEqual(self.ai_calls, [])
        self.assertEqual(self.entries()[("ai", "release")], 2)
        self.assertEqual(self.entries()[("ocr", "release")], 1)

    def test_known_ocr_bill_survives_ai_pre_send_timeout(self):
        self.prepare()
        self.ai_error = httpx.ConnectTimeout
        self.execute()
        self.execute()
        self.assertEqual(len(self.external_calls), 1)
        self.assertEqual(self.entries()[("ocr", "charge")], 1)
        self.assertEqual(self.entries()[("ai", "charge")], 0)
        self.assertEqual(self.entries()[("ai", "release")], 2)
        self.assertEqual(LedgerAttempt.objects.get().period.ledger_totals().reserved_usd, 0)

    def test_known_ocr_bill_survives_ai_uncertainty(self):
        self.prepare()
        self.ai_error = httpx.ReadTimeout
        self.execute()
        self.execute()
        self.assertEqual(len(self.external_calls), 1)
        self.assertEqual(len(self.ai_calls), 1)
        self.assertEqual(self.entries(), {("ai", "reservation"): 2, ("ocr", "reservation"): 1,
                                        ("ocr", "charge"): 1, ("ocr", "release"): 0})
        totals = LedgerAttempt.objects.get().period.ledger_totals()
        self.assertEqual((totals.reserved_usd, totals.consumed_usd), (2, 1))

    def test_unknown_ocr_delivery_retains_reservation_and_never_calls_ai(self):
        self.prepare()
        self.ocr_error = TimeoutError
        self.execute()
        self.execute()
        self.assertEqual(len(self.external_calls), 1)
        self.assertEqual(self.ai_calls, [])
        self.assertEqual(self.entries(), {("ai", "reservation"): 2, ("ocr", "reservation"): 1})
        self.assertEqual(AnalysisAttempt.objects.get(pk=self.ocr_attempt.pk).status, "uncertain")
        self.assertNotIn(SECRET, self.log.getvalue())

    def test_ocr_not_sent_releases_both_lines_without_charge(self):
        self.prepare()
        self.reply = OCRUsage(OCR_MODEL, None, "not_sent")
        self.execute()
        self.assertEqual(self.ai_calls, [])
        self.assertEqual(self.entries(), {("ai", "reservation"): 2, ("ocr", "reservation"): 1,
                                        ("ai", "release"): 2, ("ocr", "release"): 1})

    def test_invalid_ocr_usage_is_uncertain_not_zero_cost(self):
        self.prepare()
        self.reply = OCRUsage(OCR_MODEL, 2)
        self.execute()
        self.execute()
        self.assertEqual(self.ai_calls, [])
        self.assertEqual(len(self.external_calls), 1)
        self.assertEqual(self.entries(), {("ai", "reservation"): 2, ("ocr", "reservation"): 1})

    def test_selected_ocr_pages_over_frozen_cap_never_reach_simulator(self):
        self.selected, self.ocr_pages, self.page_count = (1, 2), {1, 2}, 2
        self.prepare(page_cap=1)
        self.execute()
        self.assertEqual(self.external_calls, [])
        self.assertEqual(self.ai_calls, [])
        self.assertFalse(LedgerMovement.objects.exists())

    def test_known_ocr_charge_is_preserved_when_permission_is_revoked_before_ai(self):
        self.prepare()
        original = self.simulate_ocr
        def charge_then_revoke(request):
            value = original(request)
            self.allowed = False
            return value
        self.contexts[self.ocr_attempt.pk] = replace(self.contexts[self.ocr_attempt.pk], simulate_ocr=charge_then_revoke)
        self.execute()
        self.assertEqual(len(self.external_calls), 1)
        self.assertEqual(self.ai_calls, [])
        self.assertEqual(self.entries()[("ocr", "charge")], 1)
        self.assertEqual(self.entries()[("ai", "release")], 2)
        self.assertEqual(LedgerAttempt.objects.get().period.ledger_totals().reserved_usd, 0)

    def test_sub_microusd_ocr_charge_rounds_before_releasing_difference(self):
        self.prepare(ocr_rate="0.0000005")
        self.execute()
        self.execute()
        self.assertEqual(self.entries()[("ocr", "reservation")], Decimal("0.000001"))
        self.assertEqual(self.entries()[("ocr", "charge")], Decimal("0.000001"))
        self.assertEqual(self.entries()[("ocr", "release")], 0)
        self.assertEqual(len(self.external_calls), 1)
        self.assertEqual(LedgerAttempt.objects.get().period.ledger_totals().reserved_usd, 0)

    def test_failed_ocr_checkpoint_rolls_back_both_ocr_movements_and_prevents_ai(self):
        self.prepare()
        original = LedgerMovement.record
        def fail(**kwargs):
            if kwargs["concept"] == "ocr" and kwargs["kind"] == "release":
                raise RuntimeError(SECRET)
            return original(**kwargs)
        with patch.object(LedgerMovement, "record", side_effect=fail):
            self.execute()
        self.execute()
        self.assertEqual(len(self.external_calls), 1)
        self.assertEqual(self.ai_calls, [])
        self.assertEqual(self.entries(), {("ai", "reservation"): 2, ("ocr", "reservation"): 1})
        self.assertNotIn(SECRET, self.log.getvalue())

    def test_failed_assessment_storage_does_not_undo_committed_ocr_usage(self):
        self.prepare()
        with patch.object(Assessment.objects, "create", side_effect=RuntimeError(SECRET)):
            self.execute()
        self.execute()
        self.assertEqual(len(self.external_calls), 1)
        self.assertEqual(len(self.ai_calls), 1)
        self.assertEqual(self.entries(), {("ai", "reservation"): 2, ("ocr", "reservation"): 1,
                                        ("ocr", "charge"): 1, ("ocr", "release"): 0})
        self.assertFalse(Assessment.objects.exists())
        self.assertNotIn(SECRET, self.log.getvalue())

    def test_simulator_and_new_storage_never_receive_document_text_or_secrets(self):
        self.prepare()
        self.execute()
        self.assertNotIn(SECRET, repr(self.external_calls))
        with connection.cursor() as cursor:
            for table in ("analysis_assessment", "analysis_analysisattempt", "analysis_analysisjob",
                          "analysis_ledgermovement", "procrastinate_jobs"):
                cursor.execute(f"SELECT row_to_json(row)::text FROM {table} row")
                stored = "\n".join(record[0] for record in cursor.fetchall())
                self.assertNotIn(SECRET, stored)
                self.assertNotIn("fake-analysis-key", stored)
                self.assertNotIn("Fictional temporary bytes for selected pages", stored)
        self.assertNotIn(SECRET, self.log.getvalue())
