from dataclasses import replace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from procrastinate.contrib.django.models import ProcrastinateJob

from analysis.estimates import OCRMode, QuantityRange
from analysis.models import AnalysisAttempt, AnalysisJob, BatchDecision, InitialBatch
from analysis.pricing import PriceConcept
from analysis.test_batches import BatchFixtures, MARKER
from analysis.test_estimates import OCR_MODEL, rate, workload
from companies.models import Company, Source
from content.models import ContentRequest


class BatchViewTests(BatchFixtures, TestCase):
    def setUp(self):
        super().setUp()
        self.items = (self.items[0], replace(self.items[1], workload=workload(
            output=QuantityRange(250, 250), output_token_cap=250,
            ocr_mode=OCRMode.BILLABLE, ocr_pages=QuantityRange(1, 1),
            ocr_page_cap=1, ocr_model=OCR_MODEL,
        )), self.items[2])
        self.estimate = self.price(self.items, rates=(
            rate(PriceConcept.INPUT, "1000"), rate(PriceConcept.OUTPUT, "2000"),
            rate(PriceConcept.OCR, "1"),
        ))
        self.batch = self.request()
        self.owner = get_user_model().objects.create_user(username="fictional-owner")
        self.client.force_login(self.owner)
        self.url = self.detail(self.batch)
        self.list_url = reverse("analysis:batches", args=[self.company.pk])

    def detail(self, batch, company=None):
        return reverse("analysis:batch", args=[(company or self.company).pk, batch.pk])

    def test_company_link_list_and_frozen_estimate_show_terms_without_sensitive_content(self):
        before = self.effects()
        response = self.client.get(reverse("companies:detail", args=[self.company.pk]))
        self.assertContains(response, f'href="{self.list_url}"')
        response = self.client.get(self.list_url)
        self.assertContains(response, f'href="{self.url}"')
        response = self.client.get(self.url)
        for text in (
            self.company.name, "GitHub", "Version 1", "Pending", "Fictional analysis model",
            "Eligible items</dt><dd>2", "Pending items</dt><dd>1", "4.0–6.0",
            "6.000000", "Instruction input tokens", "100–100", "900–1400", "250–750",
            "Input: 1500; output: 750", "billable · 1–1 pages; cap: 1",
            "Total call cap per item", "Margin fraction", "prompt-1", "schema-1",
            "input-policy-1", "Download permission", "Excluded from estimated cost",
            "Fictional A05 USD rate sheet", "2026-12-18T00:00:00+00:00", "(UTC)",
            "csrfmiddlewaretoken", "Accept this batch version", "Reject this batch version",
        ):
            with self.subTest(text=text):
                self.assertContains(response, text)
        self.assertNotContains(response, MARKER)
        self.assertNotContains(response, "token=")
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(self.effects(), before)
        self.assertFalse(BatchDecision.objects.exists())
        self.assertEqual(InitialBatch.objects.count(), 1)

    def test_a04_reject_request_again_and_accept_preserve_inventory_and_decisions(self):
        before = self.effects()
        with (patch("httpx.Client.send") as synchronous,
              patch("httpx.AsyncClient.send") as asynchronous,
              patch("analysis.budget.reserve") as reserve):
            self.assertRedirects(self.client.post(self.url, {"action": "rejected"}), self.url)
            response = self.client.get(self.url)
            self.assertContains(response, "Status: Rejected")
            self.assertContains(response, "Request decision again on the same estimate")
            self.assertNotContains(response, "Accept this batch version")
            response = self.client.post(self.url, {"action": "request_again"})
            second = InitialBatch.objects.get(previous=self.batch)
            self.assertRedirects(response, self.detail(second))
            self.assertEqual(second.status, "pending")
            self.assertEqual(second.version, 2)
            self.assertEqual(second.estimate, self.batch.estimate)
            self.assertEqual(second.conditions, self.batch.conditions)
            self.assertFalse(BatchDecision.objects.filter(batch=second).exists())
            self.assertEqual(second.members.count(), 3)
            # A double delivery returns the same replacement without another version.
            self.assertRedirects(self.client.post(self.url, {"action": "request_again"}), self.detail(second))
            self.assertEqual(InitialBatch.objects.count(), 2)
            self.assertEqual(self.effects(), before)
            self.assertFalse(AnalysisJob.objects.exists())
            self.assertRedirects(self.client.post(self.detail(second), {"action": "accepted"}), self.detail(second))
            response = self.client.get(self.detail(second))
            self.assertContains(response, "Status: Accepted")
            self.assertContains(response, "Previous proposal and decision")
            synchronous.assert_not_called()
            asynchronous.assert_not_called()
            reserve.assert_not_called()
        self.assertEqual(BatchDecision.objects.get(batch=self.batch).action, "rejected")
        self.assertEqual(BatchDecision.objects.get(batch=second).action, "accepted")
        # Acceptance dispatches eligible identifiers, without reading evidence or spending.
        after = self.effects()
        self.assertEqual(after[:5] + after[6:], before[:5] + before[6:])
        self.assertEqual(after[5], before[5] + 2)
        self.assertEqual(AnalysisJob.objects.filter(member__batch=second).count(), 2)
        attempts = AnalysisAttempt.objects.filter(job__member__batch=second)
        self.assertEqual(attempts.count(), 2)
        self.assertFalse(AnalysisJob.objects.filter(member__batch=self.batch).exists())
        for attempt in attempts:
            queued = ProcrastinateJob.objects.get(pk=attempt.queue_id)
            self.assertEqual((queued.task_name, queued.args),
                             ("analysis.deliver_analysis", {"attempt_id": attempt.pk}))
        self.assertEqual(self.source.resources.count(), 3)
        self.assertEqual(ContentRequest.objects.get().status, "pending")
        self.assertContains(self.client.get(reverse("companies:inventory", args=[self.company.pk])), "record-2.pdf")

    def test_repeated_acceptance_is_idempotent_and_opposite_decision_conflicts(self):
        for _ in range(2):
            self.assertRedirects(self.client.post(self.url, {"action": "accepted"}), self.url)
        self.assertEqual(BatchDecision.objects.count(), 1)
        decision = BatchDecision.objects.get(batch=self.batch)
        self.assertEqual(decision.action, "accepted")
        self.assertEqual(decision.decided_at.utcoffset().total_seconds(), 0)
        response = self.client.post(self.url, {"action": "rejected"})
        self.assertContains(response, "already has a different decision", status_code=409)
        self.assertNotContains(response, "Reject this batch version", status_code=409)
        self.assertEqual(BatchDecision.objects.get().action, "accepted")
        self.assertEqual(self.client.post(self.url, {"action": "request_again"}).status_code, 409)

    def test_missing_prices_and_empty_batches_are_visible_but_cannot_be_accepted(self):
        for items in (self.items, ()):
            with self.subTest(items=len(items)):
                self.invalidate(self.batch)
                self.batch = self.request(previous_id=self.batch.pk, estimate=self.price(items, rates=()))
                url = self.detail(self.batch)
                response = self.client.get(url)
                self.assertContains(response, "Acceptance is unavailable")
                self.assertNotContains(response, "Accept this batch version")
                if items:
                    self.assertContains(response, "Missing prices: input_tokens, output_tokens")
                self.assertEqual(self.client.post(url, {"action": "accepted"}).status_code, 409)
                self.assertFalse(BatchDecision.objects.exists())
        self.assertRedirects(self.client.post(url, {"action": "rejected"}), url)

    def test_absent_session_redirects_all_reads_and_posts_without_changes(self):
        self.client.logout()
        for url in (self.list_url, self.url):
            for method in (self.client.get, self.client.post):
                with self.subTest(url=url, method=method.__name__):
                    response = method(url, {"action": "accepted"} if method == self.client.post else {})
                    self.assertRedirects(response, f"{reverse('login')}?next={url}", fetch_redirect_response=False)
        self.assertFalse(BatchDecision.objects.exists())

    def test_foreign_company_url_cannot_read_decide_or_renew_batch(self):
        other = Company.objects.create(name="Fictional Grove")
        source, items = self.inventory(other, Source.GITHUB)
        foreign = self.request(company_source_id=source.pk, estimate=self.price(items, company=other))
        for batch, company in ((self.batch, other), (foreign, self.company)):
            url = self.detail(batch, company)
            self.assertEqual(self.client.get(url).status_code, 404)
            for action in ("accepted", "rejected", "request_again"):
                with self.subTest(batch=batch.pk, company=company.pk, action=action):
                    self.assertEqual(self.client.post(url, {"action": action}).status_code, 404)
        self.assertNotContains(self.client.get(self.list_url), self.detail(foreign, other))
        self.assertFalse(BatchDecision.objects.exists())
        self.assertEqual(InitialBatch.objects.count(), 2)
        # Submitted identities and terms cannot override the company-scoped URL.
        self.assertRedirects(self.client.post(self.url, {
            "action": "rejected", "batch_id": foreign.pk, "company_id": other.pk,
            "company_source_id": source.pk, "estimate": "forged", "pricing_complete": "true",
        }), self.url)
        self.assertEqual(InitialBatch.objects.get(pk=foreign.pk).status, "pending")
        self.assertEqual(BatchDecision.objects.get().batch_id, self.batch.pk)

    def test_stale_and_invalidated_versions_cannot_decide_the_latest_batch(self):
        self.invalidate(self.batch, "estimate_changed")
        replacement = self.request(previous_id=self.batch.pk)
        response = self.client.get(self.url)
        self.assertContains(response, "Invalidated")
        self.assertContains(response, "This proposal has been superseded")
        self.assertNotContains(response, "Accept this batch version")
        for action in ("accepted", "rejected", "request_again"):
            self.assertEqual(self.client.post(self.url, {"action": action}).status_code, 409)
        self.assertFalse(BatchDecision.objects.exists())
        self.assertEqual(InitialBatch.objects.get(pk=replacement.pk).status, "pending")

    def test_csrf_is_required_for_every_action_and_valid_token_allows_decision(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)
        for action in ("accepted", "rejected", "request_again"):
            self.assertEqual(client.post(self.url, {"action": action}).status_code, 403)
        self.assertFalse(BatchDecision.objects.exists())
        client.get(self.url)
        token = client.cookies["csrftoken"].value
        self.assertRedirects(client.post(self.url, {
            "action": "rejected", "csrfmiddlewaretoken": token,
        }), self.url)
        self.assertRedirects(client.post(self.url, {
            "action": "request_again", "csrfmiddlewaretoken": token,
        }), self.detail(InitialBatch.objects.get(previous=self.batch)))

    def test_safe_methods_unknown_actions_and_unsupported_methods_have_no_effects(self):
        for url in (self.list_url, self.url):
            self.assertEqual(self.client.head(url).status_code, 200)
            self.assertEqual(self.client.put(url).status_code, 405)
        self.assertEqual(self.client.post(self.list_url).status_code, 405)
        for data in ({}, {"action": "unknown"}):
            self.assertContains(self.client.post(self.url, data), "Select a valid batch action", status_code=400)
        self.assertFalse(BatchDecision.objects.exists())
        self.assertEqual(InitialBatch.objects.count(), 1)

    def test_company_without_estimates_has_an_empty_private_list(self):
        other = Company.objects.create(name="Fictional Empty")
        response = self.client.get(reverse("analysis:batches", args=[other.pk]))
        self.assertContains(response, "No initial analysis estimates have been prepared")
        self.assertNotContains(response, self.url)
