from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
import os
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from procrastinate.contrib.django import app
from procrastinate.contrib.django.models import ProcrastinateJob

from .downloads import _RECORD_PREFIX, transfer_record
from .models import ContentRequest, DownloadAttempt, PageDecision
from .services import decide_content_permission, request_content
from .tasks import deliver_content
from .test_requests import inventory_sample
from .test_workflow import FIXTURES, LocalBody


OBSERVED_URL = "https://documents.example/guide.pdf"
CREATED = datetime(2026, 12, 17, 15, 20, tzinfo=UTC)
HASH = "a" * 64
MARKER = "PRIVATE_EXTRACTED_TEXT_MARKER"


def _detail_url(company, resource):
    return reverse("companies:inventory_detail", args=[company.pk, resource.pk])


def run_mixed_workflow():
    """Create and process a fictional mixed PDF through the installed worker."""
    company, resource, (provenance,) = inventory_sample("Fictional Juniper", [OBSERVED_URL])
    item = request_content(company=company, resource=resource, provenance=provenance, reason="Review the guide.")
    attempt = item.downloads.get()
    data = (FIXTURES / "mixed.pdf").read_bytes()
    decide_content_permission(company_id=company.pk, request_id=item.pk, action="once", decision_id=uuid4())

    @asynccontextmanager
    async def local_response(url, *, authorize_contact, deadline):
        assert url == OBSERVED_URL and await authorize_contact(url)
        yield LocalBody(data)

    with patch("content.downloads.open_download", local_response):
        with app.replace_connector(app.connector.get_worker_connector()):
            with app.open():
                app.run_worker(queues=["content"], wait=False)
    attempt.refresh_from_db()
    assert attempt.state == DownloadAttempt.State.COMPLETE
    assert transfer_record(attempt)["sha256"] == sha256(data).hexdigest()
    return company, resource, attempt


class ResultViewsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_user("test-owner")
        cls.company, cls.resource, (cls.provenance, cls.alternate) = inventory_sample(
            "Fictional Juniper", [OBSERVED_URL, "https://documents.example/alternate.pdf"],
        )
        cls.item = ContentRequest.objects.create(company=cls.company, resource=cls.resource,
                                                provenance=cls.provenance, reason="Fictional review.")
        cls.url = _detail_url(cls.company, cls.resource)

    def setUp(self):
        self.client.force_login(self.owner)

    def attempt(self, state, *, cause=None, coverage=None, digest=None, item=None, at=CREATED):
        checkpoint = b"encrypted-active-destination"
        if cause is not None or digest is not None:
            data = {"sha256": digest, "workflow": {"cause": cause, "coverage": coverage, "text": MARKER}}
            checkpoint = _RECORD_PREFIX + json.dumps(data).encode("ascii")
        return (item or self.item).downloads.create(state=state, checkpoint=checkpoint, created_at=at)

    def test_authentication_and_company_resource_and_provenance_boundaries(self):
        attempt = self.attempt("failed", cause="corrupt")
        self.assertRedirects(Client().get(self.url), f"{reverse('login')}?next={self.url}")
        self.assertEqual(self.client.post(self.url).status_code, 405)

        other, foreign_resource, (foreign_provenance,) = inventory_sample("Fictional Birch", [OBSERVED_URL])
        self.assertEqual(self.client.get(_detail_url(other, self.resource)).status_code, 404)
        self.assertEqual(self.client.get(_detail_url(self.company, foreign_resource)).status_code, 404)
        (wrong_company, wrong_provenance) = ContentRequest.objects.bulk_create([
            ContentRequest(company=other, resource=self.resource, provenance=self.provenance, reason="Fictional."),
            ContentRequest(company=self.company, resource=self.resource, provenance=foreign_provenance,
                           reason="Fictional."),
        ])
        hidden = [self.attempt("failed", cause="corrupt", item=item) for item in (wrong_company, wrong_provenance)]
        response = self.client.get(self.url)
        self.assertContains(response, f"Content attempt #{attempt.pk}")
        self.assertIn("no-store", response.headers["Cache-Control"])
        for excluded in hidden:
            self.assertNotContains(response, f'id="content-attempt-{excluded.pk}"')

    def test_renders_attempt_states_and_controlled_causes(self):
        for state, cause, expected in (
            ("ready", None, "Queued"),
            ("running", None, "In progress"),
            ("waiting", None, "Awaiting download permission"),
            ("waiting", "size_decision_required", "Awaiting size approval"),
            ("complete", None, "Download complete"),
            ("complete", "complete", "Processing complete"),
            ("failed", "corrupt", "The document could not be read."),
            ("failed", "protected", "Protected document"),
            ("failed", "unsupported", "Unsupported format"),
            ("failed", "timeout", "The time limit was reached."),
            ("failed", "memory_limit", "The processor memory limit was reached."),
            ("failed", "space_limit", "The processor temporary storage limit was reached."),
            ("failed", "version_changed", "The retrieved document differs"),
            ("failed", "interrupted", "The attempt was interrupted"),
            ("rejected", "rejected", "The owner rejected the download request."),
            ("failed", MARKER, "No recorded cause is available."),
        ):
            with self.subTest(state=state, cause=cause):
                coverage = {"page_count": 1, "pages_read": 1} if cause == "complete" else None
                if cause in ("protected", "unsupported"):
                    coverage = {"page_count": None, "pages_read": 0}
                self.attempt(state, cause=cause, coverage=coverage)
                response = self.client.get(self.url)
                self.assertContains(response, expected)
                if cause in ("protected", "unsupported"):
                    self.assertContains(response, "0 pages read · total unknown")
                self.assertNotContains(response, MARKER)
                self.assertNotContains(response, "encrypted-active-destination")

    def test_page_decisions_and_refetch_keep_fingerprints_and_dates_separate(self):
        for action, expected in (
            ("pending", "Awaiting page decision"), ("discard", "Discarded"),
            ("select", "Page decision recorded"), ("all", "All pages"),
        ):
            with self.subTest(action=action):
                original = self.attempt("complete", cause="awaiting_pages")
                refetch = self.attempt("waiting") if action in ("all", "select") else None
                PageDecision.objects.create(
                    attempt=original, sha256=HASH, page_count=10, action=action, refetch=refetch,
                    ranges=[[2, 4], [8, 8]] if action == "select" else [],
                    counted_at=CREATED + timedelta(seconds=1),
                    decided_at=None if action == "pending" else CREATED + timedelta(seconds=2),
                    ocr_if_needed=action == "select",
                )
                with timezone.override("Europe/Paris"):
                    response = self.client.get(self.url)
                self.assertContains(response, expected)
                self.assertContains(response, "0 of 10 pages read")
                self.assertContains(response, "2026-12-17 15:20:01 UTC")
                self.assertContains(response, f'<code>{HASH}</code>', count=1)
                if action != "pending":
                    self.assertContains(response, "2026-12-17 15:20:02 UTC")
                if action == "select":
                    self.assertContains(response, "2–4, 8", count=2)
                if refetch:
                    self.assertContains(response, "10 pages counted · reading coverage unavailable")
                PageDecision.objects.filter(attempt=original).delete()
                self.item.downloads.all().delete()

    def test_mixed_coverage_in_timeline_and_only_whitelisted_evidence_in_html(self):
        coverage = {
            "format": "pdf", "page_count": 3, "pages_read": 2, "partial": True,
            "limits": ["estimated_tokens", MARKER], "details_truncated": True, "text": MARKER,
            "pages": [
                {"number": 1, "method": "native", "cause": "read", "text": MARKER},
                {"number": 2, "method": "ocr", "cause": "read", "quality": "low"},
                {"number": 3, "method": "ocr", "cause": "illegible", "quality": MARKER},
            ],
        }
        original = self.attempt("complete", digest=HASH, cause="complete", coverage=coverage)
        newer = self.attempt("running", at=CREATED + timedelta(seconds=2))
        invalid = self.attempt("failed", digest=MARKER, cause="corrupt")
        invalid.checkpoint = _RECORD_PREFIX + b"{bad-json"
        invalid.save(update_fields=["checkpoint"])
        response = self.client.get(self.url)
        html = response.content.decode()
        self.assertLess(html.index(f'id="content-attempt-{newer.pk}"'), html.index(f'id="content-attempt-{original.pk}"'))
        self.assertContains(response, f'href="#observation-{self.provenance.observation_id}"')
        self.assertContains(response, f"Provenance #{self.provenance.pk} · Observation #{self.provenance.observation_id}")
        self.assertContains(response, "Partial coverage")
        self.assertContains(response, "2 of 3 pages read")
        self.assertContains(response, '<tr><th scope="row">1</th><td>Native text</td><td>Read</td></tr>', html=True)
        self.assertContains(response, '<tr><th scope="row">2</th><td>OCR</td><td>Read · Low confidence</td></tr>', html=True)
        self.assertContains(response, '<tr><th scope="row">3</th><td>OCR</td><td>Illegible — no readable words</td></tr>', html=True)
        self.assertContains(response, "Estimated token limit reached")
        self.assertContains(response, "Page details are limited.")
        self.assertNotContains(response, MARKER)


@skipUnless(os.environ.get("VAMPAMAX_TEST_PROCESSOR") == "1", "requires isolated processor sockets")
class ProcessorResultViewTests(TransactionTestCase):
    def test_real_mixed_pdf_is_readable_as_metadata_in_authenticated_history(self):
        self.addCleanup(ProcrastinateJob.objects.filter(task_name=deliver_content.name).delete)
        company, resource, attempt = run_mixed_workflow()
        self.client.force_login(get_user_model().objects.create_user("test-owner"))
        response = self.client.get(_detail_url(company, resource))
        self.assertContains(response, f'id="content-attempt-{attempt.pk}"')
        self.assertContains(response, "2 of 3 pages read")
        self.assertContains(response, "Illegible — no readable words")
        self.assertNotContains(response, "Fictional Orchid")
        self.assertNotContains(response, "Native Juniper")
