"""From a fictional index page to the exact assessment reviewed by the owner."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import StringIO
import json
import logging
from secrets import token_urlsafe
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID, uuid4

from django.test import Client, TransactionTestCase
from django.urls import reverse
from procrastinate.contrib.django.models import ProcrastinateJob

from analysis import test_evidence as sample
from analysis.batches import BatchConditions, request_batch
from analysis.estimates import EstimateItem, PendingReason, estimate_batch
from analysis.evidence import EVIDENCE_POLICY_VERSION, RedactionPlan
from analysis.incremental import version_key
from analysis.models import (
    AnalysisAttempt, Assessment, AssessmentReview, InitialBatch, LedgerAttempt, LedgerMovement,
)
from analysis.prompts import PROMPT_VERSION
from analysis.resume import resume_pending
from analysis.schema import ASSESSMENT_SCHEMA_VERSION
from analysis.test_assessments import result
from analysis.test_incremental import MODEL
from companies.models import CompanyQuery, Source
from content import processing, services
from content.downloads import transfer_record
from content.models import ContentRequest
from content.test_workflow import LocalBody
from inventory.absence import ScopedPageResult
from inventory.connectors.contracts import PageCoverage
from inventory.models import QueryAbsence
from inventory.runner import create_search_run, run_next_page
from notifications.models import NotificationEvent, NotificationItem
from notifications.test_acceptance import DAY, HIGH, PUBLIC, STABLE, AcceptanceFlow, reference

from .test_fixtures import make_reference
from .test_review_views import ReviewInputs


class InboxFlow(AcceptanceFlow):
    def request_document(self, observation):
        url = reverse("companies:provenance_requests", args=[
            self.company.pk, observation.resource_id, observation.provenance.pk,
        ])
        response = self.post_action(url, {"reason": "Check the fictional publication context."})
        item = ContentRequest.objects.select_related("provenance").get(provenance=observation.provenance)
        self.assertRedirects(response, reverse("companies:permission", args=[self.company.pk, item.pk]))
        return item


class InventoryAcceptanceTests(InboxFlow, TransactionTestCase):
    def test_a04_reject_then_request_again_with_notifications_enabled(self):
        rows = self.observe(STABLE, HIGH, PUBLIC)
        pending = self.request_document(rows["H-17"])
        items = tuple(
            EstimateItem(obs.resource_id, obs.pk, pending_reason=PendingReason.DOWNLOAD_PERMISSION)
            if obs.resource_id == pending.resource_id else EstimateItem(obs.resource_id, obs.pk, self.load)
            for obs in rows.values()
        )
        batch = request_batch(
            company_source_id=self.source.pk, request_id=uuid4(),
            conditions=BatchConditions(PROMPT_VERSION, ASSESSMENT_SCHEMA_VERSION, EVIDENCE_POLICY_VERSION),
            estimate=estimate_batch(company_id=self.company.pk, model=MODEL, items=items,
                                    rates=self.rates, at=self.priced_at),
        )
        url = reverse("analysis:batch", args=[self.company.pk, batch.pk])
        self.assertRedirects(self.post_action(url, {"action": "rejected"}), url)
        self.assertContains(self.client.get(url), "Status: Rejected")
        response = self.post_action(url, {"action": "request_again"})
        next_batch = InitialBatch.objects.get(previous=batch)
        self.assertRedirects(response, reverse("analysis:batch", args=[self.company.pk, next_batch.pk]))
        self.assertEqual((next_batch.status, next_batch.members.count()), ("pending", 3))
        self.drain("content")
        self.assertEqual(pending.downloads.get().state, "waiting")
        self.worker()
        self.clock.advance(DAY)
        self.tick()
        self.drain("notifications")
        self.assertEqual((self.factory_calls, self.calls, self.telegram.attempts), ([], [], 0))
        for model in (AnalysisAttempt, Assessment, LedgerAttempt, LedgerMovement, NotificationItem, NotificationEvent):
            self.assertFalse(model.objects.exists(), model.__name__)
        self.inventory_visible()
        self.assertContains(self.client.get(self.inbox), "Reference only", count=3)

    def test_a21_historical_capture_and_later_source_absence_preserve_pending_review(self):
        archive = self.company.sources.create(source=Source.WAYBACK, enabled=True)
        captured = datetime(2026, 11, 12, 12, tzinfo=UTC)
        original = replace(make_reference("Guide", captured), name="Fictional archived reference sheet")
        archive.queries.create(kind=CompanyQuery.Kind.LITERAL, original_text=original.url, enabled=True)

        def page(source, *references):
            run = create_search_run(source.pk)
            run_next_page(run.pk, lambda request: ScopedPageResult(
                request=request, scope_key=source.source, references=references,
                coverage=PageCoverage.COMPLETE if references else PageCoverage.EMPTY,
            ))
            return run.queries.get()

        page(archive)
        capture = replace(original, captured_at=captured, provider_id="archive-007")
        historical = page(archive, capture).observations.get()
        previous = page(self.source, original).observations.get()
        self.outputs[historical.resource_id] = result(
            priority="low", description="The archive records an earlier publication.",
            uncertainties=["A historical capture cannot establish present availability."],
        )
        self.worker()
        assessment = self.assessed(historical)
        self.clock.advance(DAY)
        missing = page(self.source)
        self.worker()
        absence = QueryAbsence.objects.get()
        self.assertEqual((absence.previous_observation, absence.search_run_query), (previous, missing))
        for obs in (historical, previous):
            obs.resource.refresh_from_db()
            self.assertEqual((obs.resource.first_detected_at, obs.resource.last_observed_at),
                             (obs.observed_at, obs.observed_at))
            timeline = self.client.get(reverse("companies:inventory_detail", args=[self.company.pk, obs.resource_id]))
            self.assertContains(timeline, original.url)
            self.assertContains(timeline, obs.observed_at.strftime("%Y-%m-%d %H:%M:%S UTC"))
            if obs == historical:
                self.assertContains(timeline, "2026-11-12 12:00:00 UTC")
                self.assertContains(timeline, "archive-007")
                self.assertIsNone(obs.published_at)
                self.assertNotContains(timeline, "Absent from this query")
            else:
                self.assertContains(timeline, "Absent from this query")
                self.assertContains(timeline, f'href="#observation-{previous.pk}"')
        detail = self.client.get(reverse("inbox:assessment_detail", args=[
            self.company.pk, assessment.resource_id, assessment.pk,
        ]))
        self.assertContains(detail, assessment.evidence_version)
        self.assertContains(detail, "A historical capture cannot establish present availability.")
        self.assertContains(detail, "Pending review")
        self.assertEqual((len(self.calls), Assessment.objects.count()), (1, 1))
        self.assertFalse(AssessmentReview.objects.exists())
        self.assertFalse(NotificationEvent.objects.exists())


class ReviewAcceptanceTests(InboxFlow, TransactionTestCase):
    def detail_url(self, assessment):
        return reverse("inbox:assessment_detail", args=[self.company.pk, assessment.resource_id, assessment.pk])

    def sign_in_from_alert(self, path, assessment):
        password = token_urlsafe(32)
        self.owner.set_password(password)
        self.owner.save(update_fields=["password"])
        self.client = Client(enforce_csrf_checks=True)
        response = self.client.get(path)
        self.assertRedirects(response, f"{reverse('login')}?next={path}", fetch_redirect_response=False)
        login = self.client.get(response.url)
        self.assertNotContains(login, assessment.evidence_version)
        self.assertNotContains(login, assessment.result["description"])
        detail = self.client.post(reverse("login"), {
            "username": self.owner.username, "password": password, "next": login.context["next"],
            "csrfmiddlewaretoken": self.client.cookies["csrftoken"].value,
        }, follow=True)
        self.assertEqual(detail.redirect_chain, [(path, 302)])
        self.assertEqual(detail.context["assessment"], assessment)
        self.assertEqual(detail.context["resource"].current_version, assessment.evidence_version)
        self.assertContains(detail, "Content · 1 pages read")
        self.assertContains(detail, f"Provenance #{assessment.provenance_id}")

    def review(self, assessment, state, reason):
        url = self.detail_url(assessment)
        detail = self.client.get(url)
        self.assertContains(detail, "Preliminary assessment")
        self.assertContains(detail, "Pending review")
        self.assertContains(detail, assessment.evidence_version)
        self.assertEqual(assessment.evidence_version, version_key(assessment.observation))
        self.assertContains(detail, assessment.result["priority"].capitalize() + " priority")
        self.assertContains(detail, assessment.result["confidence"].capitalize() + " confidence")
        self.assertContains(detail, assessment.result["description"])
        for field in ("risk_evidence", "uncertainties", "proposed_review"):
            self.assertContains(detail, assessment.result[field][0])
        form = ReviewInputs(url)
        form.feed(detail.content.decode())
        self.assertEqual(form.hidden["assessment_id"], str(assessment.pk))
        self.assertEqual(self.client.post(url, {**form.hidden, "state": state, "reason": ""}).status_code, 400)
        self.assertFalse(assessment.reviews.exists())
        response = self.client.post(url, {**form.hidden, "state": state, "reason": reason}, follow=True)
        self.assertEqual(response.redirect_chain, [(url, 302)])
        self.assertContains(response, reason)
        review = assessment.reviews.get()
        self.assertEqual((review.reviewer, review.state, review.reason), (self.owner, state, reason))
        self.assertEqual(review.assessment.evidence_version, assessment.evidence_version)
        self.assertFalse(assessment.is_confirmed)
        return review

    def context(self, *, attempt_id):
        context = super().context(attempt_id=attempt_id)
        if context.permit.provenance_id != self.document.provenance_id:
            return context

        async def read(request):
            await services.process_delivery(company_id=self.company.pk, attempt_id=self.download.pk, evidence=request)

        return replace(context, read_evidence=read,
                       permit=replace(context.permit, allowed_ranges=((1, 1),), allow_ocr=True),
                       redaction=RedactionPlan((("person", sample.PERSON),), entities_reviewed=True))

    def respond(self, request, attempt, target, version):
        if target.observation_id == self.document.provenance.observation_id:
            body = json.loads(request.content)
            excerpt, = json.loads(body["input"][0]["content"][0]["text"])["evidence"]
            self.assertLessEqual(len(excerpt), 500)
            self.assertTrue(sample.TEXT_MARKER in excerpt and "[PERSON_1]" in excerpt)
            self.assertFalse(any(value in excerpt for value in (sample.SECRET_MARKER, sample.PERSON, sample.TEXT)))
        return super().respond(request, attempt, target, version)

    @asynccontextmanager
    async def download_response(self, url, *, authorize_contact, deadline):
        self.assertEqual(url, self.document.provenance.url)
        self.assertTrue(await authorize_contact(url))
        self.contacts += 1
        yield LocalBody(self.pdf)

    async def processor_socket(self):
        # Return the isolated processor's wire format. The normal client still
        # validates the receipt, selected page, coverage and temporary evidence.
        reader = asyncio.StreamReader()
        reader.feed_data(processing.RESULT.pack(
            UUID(int=self.download.pk).bytes, 0, len(self.pdf), sha256(self.pdf).digest(),
        ))
        info = {"format": "pdf", "page_count": 1}
        for frame in (
            {**info, "cause": "ready"},
            {**info, "cause": "complete", "pages_read": 1, "characters": len(sample.TEXT),
             "estimated_tokens": 500, "partial": False, "details_truncated": False, "limits": [],
             "pages": [{"number": 1, "method": "native", "cause": "read", "quality": None}],
             "evidence_pages": [{"number": 1, "text": sample.TEXT}]},
        ):
            payload = json.dumps(frame).encode()
            reader.feed_data(processing.FRAME.pack(len(payload)) + payload)
        reader.feed_eof()
        self.writer = Mock(drain=AsyncMock())
        return reader, self.writer

    def test_a06_a16_a20_grant_one_read_follow_alert_review_and_preserve_v1(self):
        log = StringIO()
        handler = logging.StreamHandler(log)
        logging.getLogger().addHandler(handler)
        self.addCleanup(logging.getLogger().removeHandler, handler)
        self.contacts = 0
        self.pdf = sample.fictional_pdf([sample.TEXT])
        self.enterContext(patch("content.downloads.open_download", self.download_response))
        self.enterContext(patch("content.processing._connect", self.processor_socket))
        self.observe(STABLE)
        first = self.observe(STABLE, HIGH)["H-17"]
        self.document = self.request_document(first)
        self.download = self.document.downloads.get()
        self.worker()
        self.download.refresh_from_db()
        self.assertEqual((self.download.state, self.contacts, self.calls), ("waiting", 0, []))
        self.assertFalse(LedgerMovement.objects.exists())
        self.assertFalse(NotificationEvent.objects.exists())
        permission = reverse("companies:permission", args=[self.company.pk, self.document.pk])
        self.assertContains(self.client.get(self.inbox), f'href="{permission}?origin=1"')
        decision = reverse("companies:permission_decide", args=[self.company.pk, self.document.pk])
        form = ReviewInputs(decision)
        form.feed(self.client.get(permission + "?origin=1").content.decode())
        self.assertRedirects(self.client.post(decision, {**form.hidden, "action": "once"}), permission)
        self.assertEqual(self.contacts, 0)
        self.assertEqual(resume_pending(), (AnalysisAttempt.objects.get().pk,))
        # The analysis worker must open the transient evidence window first.
        # The earlier content delivery then sees a completed transfer.
        self.worker()
        self.drain("content")
        self.download.refresh_from_db()
        self.assertEqual((self.contacts, self.download.state), (1, "complete"))
        grant = self.document.permission_events.get(action="once")
        self.assertEqual(self.download.hops.get().access, grant.effects.get(action="use"))
        self.writer.close.assert_called_once()
        scope = json.loads(self.writer.write.call_args.args[0][processing.FRAME.size:])
        self.assertEqual((scope["ranges"], scope["evidence"]), ([[1, 1]], True))
        original = self.assessed(first)
        self.assertEqual((original.content_attempt_id, original.content_sha256),
                         (self.download.pk, sha256(self.pdf).hexdigest()))
        self.assertEqual(original.coverage["pages"][0]["method"], "native")
        self.assertEqual(transfer_record(self.download)["sha256"], original.content_sha256)
        ledger = LedgerAttempt.objects.get(work_id=AnalysisAttempt.objects.get().job_id)
        self.assertCountEqual(LedgerMovement.objects.filter(attempt=ledger, concept="ai").values_list(
            "kind", "amount_usd"), [("reservation", 3), ("charge", 2), ("release", 1)])
        budget = self.client.get(reverse("analysis:budget", args=[self.company.pk]))
        self.assertEqual((budget.context["balance"], ledger.period.available_usd()), (8, 8))
        alert = NotificationEvent.objects.get(kind="alert")
        self.assertEqual((alert.item.assessment_id, alert.item.evidence_version),
                         (original.pk, original.evidence_version))
        path = self.deliver(alert, "High priority · Low confidence", f"Assessment #{original.pk}")
        self.assertEqual(path, self.detail_url(original))
        self.sign_in_from_alert(path, original)
        review = self.review(original, "in_review", "The confidential label lacks publication context.")

        self.clock.advance(timedelta(minutes=2))
        revised = reference("H-17", revision=2)
        current = self.observe(STABLE, revised, PUBLIC)
        self.outputs[current["H-18"].resource_id] = result(
            category="contracts_commercial_information", priority="medium", confidence="high",
            description="A fictional contract was intentionally published.",
            risk_evidence=["The public register documents intentional publication."],
            uncertainties=["The publication purpose still requires verification."],
            proposed_review=["Check the register entry against the contract."],
        )
        self.worker()
        self.observe(STABLE, revised, PUBLIC)
        self.worker()
        updated, public = self.assessed(current["H-17"]), self.assessed(current["H-18"])
        self.assertEqual(updated.resource_id, original.resource_id)
        self.assertNotEqual(updated.evidence_version, original.evidence_version)
        self.assertEqual((len(self.calls), Assessment.objects.count(), NotificationItem.objects.count()), (3, 3, 3))
        self.assertCountEqual(NotificationEvent.objects.values_list("item__assessment_id", flat=True),
                              [original.pk, updated.pk])
        latest = NotificationEvent.objects.get(item__assessment=updated)
        self.assertEqual(self.deliver(latest, f"Assessment #{updated.pk}"), self.detail_url(updated))
        historical = self.client.get(path)
        self.assertEqual(historical.context["assessment"].evidence_version, original.evidence_version)
        self.assertEqual(historical.context["resource"].current_version, updated.evidence_version)
        self.assertContains(historical, "Historical assessment")
        self.assertContains(historical, original.evidence_version)
        self.assertContains(historical, review.reason)
        self.assertContains(historical, f'href="{self.detail_url(updated)}"')
        self.assertEqual(AssessmentReview.objects.get().assessment_id, original.pk)
        self.review(public, "false_positive", "The register verifies intentional publication.")
        self.assertEqual(updated.review_state, "pending")
        self.assertContains(self.client.get(self.inbox), "False positive")
        self.assertEqual((self.contacts, self.telegram.attempts), (1, 2))
        queued = json.dumps(list(ProcrastinateJob.objects.values_list("args", flat=True)), ensure_ascii=False)
        surfaces = (queued, log.getvalue(), bytes(self.download.checkpoint).decode())
        for value in (sample.SECRET_MARKER, sample.TEXT_MARKER, sample.PERSON, "fictional-key",
                      "123:fictional_acceptance", "fictional-index", "VampaMax · Possible exposure"):
            self.assertFalse(any(value in surface for surface in surfaces),
                             "Private material escaped its transient boundary.")
