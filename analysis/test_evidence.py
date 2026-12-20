import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
from io import StringIO
import json
import logging
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory, TemporaryFile
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from asgiref.sync import async_to_sync, sync_to_async
from django.db import connection
from django.test import SimpleTestCase, TransactionTestCase
from django.utils import timezone

from analysis.evidence import (
    EvidencePermit, EvidenceRequest, RedactionPlan, _Redactor, consume_indexed_evidence,
)
from analysis.schema import validate_coverage
from content import processing, services
from content.downloads import transfer_record
from content.models import DownloadAttempt, PageDecision
from content.pages import PageScope
from content.permissions import revoke_permission
from content.test_requests import inventory_sample
from content.test_workflow import LocalBody
from processor import protocol


URL = "https://github.com/fictional-juniper/records/blob/main/guide.pdf"
BODY = b"FICTIONAL_612_ORIGINAL_BYTES"
TEXT_MARKER = "FICTIONAL_612_TRANSIENT_TEXT"
SECRET_MARKER = "FICTIONAL_612_SECRET_VALUE"
PERSON = "Fictional Paula"
TEXT = (f"Contact {PERSON} about confidential company records and publication review.\n"
        "Write to paula@fictional.example for the indexed review procedure.\n"
        f"password={SECRET_MARKER}\n"
        f"{TEXT_MARKER} is temporary source material and must not be stored.\n"
        + "Review publication context and authorization before any exposure decision. " * 20)


def fictional_pdf(texts):
    """Tiny in-memory native PDF; no new fixture files or dependencies."""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"", b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for text in texts:
        page_id = len(objects) + 1
        kids.append(f"{page_id} 0 R")
        objects.append((f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                        f"/Resources << /Font << /F1 3 0 R >> >> /Contents {page_id + 1} 0 R >>").encode())
        lines = [line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for line in text.splitlines()]
        stream = ("BT /F1 8 Tf 20 760 Td 12 TL " + " T* ".join(f"({line}) Tj" for line in lines) + " ET").encode()
        objects.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream")
    objects[1] = f"<< /Type /Pages /Count {len(kids)} /Kids [{' '.join(kids)}] >>".encode()
    data = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, body in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f"{number} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = len(data)
    data.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        data.extend(f"{offset:010d} 00000 n \n".encode())
    data.extend(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(data)


class RedactionTests(SimpleTestCase):
    def test_entities_contacts_urls_secrets_and_identifiers_are_removed_consistently(self):
        plan = RedactionPlan((("person", PERSON), ("internal", "Project Juniper")), True)
        redactor = _Redactor(plan)
        try:
            value = redactor.redact(TEXT + "\nProject Juniper has internal records.\n"
                                    "The reference is https://fictional.example/a?token=fictional.\n"
                                    "Telephone +33 123 456 789 and host 10.1.2.3 need review.")
            self.assertIn("[PERSON_1]", value)
            self.assertIn("[CONTACT_1]", value)
            self.assertIn("[INTERNAL_1]", value)
            self.assertNotIn(PERSON, value)
            for marker in (SECRET_MARKER, "paula@", "token=", "https://", "Project Juniper", "10.1.2.3"):
                self.assertNotIn(marker, value)
            self.assertIn("[PERSON_1]", redactor.redact(f"Contact {PERSON} about confidential records."))
        finally:
            redactor.close()
        self.assertEqual(redactor.labels, {})
        self.assertIsNone(redactor.plan)

    def test_unreviewed_residual_sensitive_and_useless_fragments_are_omitted(self):
        self.assertEqual(_Redactor(RedactionPlan()).redact(TEXT), "")
        redactor = _Redactor(RedactionPlan(entities_reviewed=True))
        for value in ("Only -----BEGIN PRIVATE KEY----- incomplete", "Opaque " + "a" * 40,
                      f"password={SECRET_MARKER}", "private text " * 10001):
            self.assertEqual(redactor.redact(value), "")
        redactor.close()

    def test_processor_default_is_metadata_only_and_opt_in_keeps_selected_pages(self):
        pages = [SimpleNamespace(number=2, cause="read", method="native", quality=None,
                                 text=TEXT, read=True)]
        read = SimpleNamespace(pages_read=1, partial=True, characters=len(TEXT),
                               estimated_tokens=500, limits=[], interruption=None, pages=pages)
        with patch.dict(sys.modules, {"processor.ocr": SimpleNamespace(read_document=lambda *args, **kwargs: read)}):
            default = protocol._coverage(Path("fictional"), 10, "pdf", (((2, 2),), False), 1)
            explicit = protocol._coverage(Path("fictional"), 10, "pdf", (((2, 2),), False, True), 1)
        self.assertNotIn("evidence_pages", default)
        self.assertNotIn(TEXT_MARKER, json.dumps(default))
        self.assertEqual(explicit["evidence_pages"], [{"number": 2, "text": TEXT}])

    def test_untrusted_raw_pages_cannot_escape_selection_and_raw_buffers_are_cleared(self):
        async def run(number):
            raw = {"format": "pdf", "page_count": 10, "cause": "complete", "pages_read": 1,
                   "characters": len(TEXT), "estimated_tokens": 500, "partial": True,
                   "details_truncated": False, "limits": [],
                   "pages": [{"number": 2, "cause": "read", "method": "native", "quality": None}],
                   "evidence_pages": [{"number": number, "text": TEXT}]}
            class Writer:
                def write(self, payload):
                    self.payload = payload
                def write_eof(self):
                    pass
            staged = processing._StagedDocument(processing.DocumentInfo("pdf", 10, "ready"), None, Writer())
            calls = []
            async def consume(metadata, pages):
                calls.append(pages[0]["text"])
            with patch.object(staged, "_read", return_value=raw):
                if number == 2:
                    await staged.read_evidence(PageScope(((2, 2),), False), consume)
                    self.assertEqual(calls, [TEXT])
                else:
                    with self.assertRaises(processing.ProcessingError):
                        await staged.read_evidence(PageScope(((2, 2),), False), consume)
                    self.assertEqual(calls, [])
            self.assertEqual(raw, {})
        async_to_sync(run)(2)
        async_to_sync(run)(4)


class EvidenceTests(TransactionTestCase):
    def setUp(self):
        self.company, self.resource, provenances = inventory_sample("Fictional Juniper", [URL])
        self.provenance = provenances[0]
        self.item = services.request_content(company=self.company, resource=self.resource,
                                             provenance=self.provenance, reason="Review fictional indexed evidence.")
        self.attempt = self.item.downloads.get()
        # Procrastinate tables are unmanaged and Django flush does not clear them.
        self.addCleanup(services.delivery_jobs(self.attempt.pk).delete)
        self.grant = services.decide_content_permission(company_id=self.company.pk, request_id=self.item.pk,
                                                       action="standing", decision_id=uuid4())
        self.allowed = True
        self.permit = EvidencePermit(
            self.company.pk, self.resource.pk, self.provenance.observation_id, self.provenance.pk,
            timezone.now() + timedelta(minutes=5), lambda: self.allowed,
            allowed_ranges=((1, 10),), allow_ocr=True, ai_allowed=True,
        )
        self.plan = RedactionPlan((("person", PERSON),), entities_reviewed=True)
        self.windows, self.received, self.raw_scopes = [], [], []
        self.contacts = []
        self.page_count = 1
        self.request = EvidenceRequest(self.permit, self.plan, self.consume)
        self.log = StringIO()
        self.handler = logging.StreamHandler(self.log)
        logging.getLogger().addHandler(self.handler)
        self.addCleanup(logging.getLogger().removeHandler, self.handler)
        self.temp = self.enterContext(TemporaryDirectory())
        self.files = []

    async def consume(self, window):
        self.windows.append(window)
        self.received.append(await window.read())

    def temporary(self, *args, **kwargs):
        file = TemporaryFile(*args, dir=self.temp, **kwargs)
        self.files.append(file)
        return file

    @asynccontextmanager
    async def response(self, url, *, authorize_contact, deadline):
        self.assertTrue(await authorize_contact(url))
        self.contacts.append(url)
        yield LocalBody(BODY)

    @asynccontextmanager
    async def processor(self, response, *, attempt_id):
        parent = self
        class Staged:
            info = processing.DocumentInfo("pdf", parent.page_count, "ready")
            async def read_pages(self, scope):
                raise AssertionError("Evidence tests must not fall through to an unguarded reader.")
            async def read_evidence(self, scope, consume):
                parent.raw_scopes.append((tuple(scope.pages()), scope.ocr_if_needed))
                metadata = {"format": "pdf", "page_count": parent.page_count, "pages_read": len(tuple(scope.pages())),
                            "partial": parent.page_count != len(tuple(scope.pages())), "details_truncated": False,
                            "characters": len(TEXT), "estimated_tokens": 1000, "limits": [], "cause": "complete",
                            "pages": [{"number": number, "cause": "read", "method": "native", "quality": None}
                                      for number in scope.pages()]}
                raw = [{"number": number, "text": TEXT} for number in scope.pages()]
                try:
                    await consume(metadata, raw)
                finally:
                    raw.clear()
                return metadata
        yield Staged()

    def run_delivery(self, *, real=False):
        with (patch("content.downloads.open_download", self.response),
              patch("content.temporary.TemporaryFile", self.temporary)):
            if real:
                async_to_sync(services.process_delivery)(company_id=self.company.pk, attempt_id=self.attempt.pk,
                                                         evidence=self.request)
            else:
                with patch("content.services.inspect_response", self.processor):
                    async_to_sync(services.process_delivery)(company_id=self.company.pk, attempt_id=self.attempt.pk,
                                                             evidence=self.request)

    def assert_no_durable_input(self):
        self.assertTrue(all(file.closed for file in self.files))
        self.assertEqual(list(Path(self.temp).iterdir()), [])
        with connection.cursor() as cursor:
            for table in connection.introspection.table_names():
                cursor.execute(f"SELECT row_to_json(row)::text FROM {connection.ops.quote_name(table)} row")
                rows = "\n".join(record[0] for record in cursor.fetchall())
                for marker in (BODY.decode(), TEXT_MARKER, SECRET_MARKER, PERSON, "Native Juniper", "Fictional Orchid"):
                    self.assertNotIn(marker, rows, table)
                    self.assertNotIn(marker.encode().hex(), rows, table)
        for marker in (BODY.decode(), TEXT_MARKER, SECRET_MARKER, PERSON, "Native Juniper", "Fictional Orchid"):
            self.assertNotIn(marker, self.log.getvalue())
            self.assertNotIn(marker, repr(self.request))

    def test_success_delivers_only_bounded_redacted_fragments_and_closes_window(self):
        self.run_delivery()
        self.assertEqual(len(self.received), 1)
        fragments = self.received[0]
        self.assertEqual([fragment.page for fragment in fragments], [1])
        self.assertLessEqual(sum(len(fragment.text) for fragment in fragments), 2000)
        self.assertLessEqual(len(fragments[0].text), 500)
        self.assertIn("[PERSON_1]", fragments[0].text)
        self.assertNotIn(SECRET_MARKER, fragments[0].text)
        self.assertNotIn("paula@", fragments[0].text)
        self.assertEqual(async_to_sync(self.windows[0].read)(), ())
        self.assertNotIn(TEXT_MARKER, repr(fragments))
        self.attempt.refresh_from_db()
        self.assertEqual(transfer_record(self.attempt)["workflow"]["coverage"]["pages_read"], 1)
        self.assertEqual(self.request.metadata["provenance_id"], self.provenance.pk)
        self.assertEqual(self.request.metadata["content_sha256"], sha256(BODY).hexdigest())
        self.assertEqual(self.request.metadata["excerpt_pages"], (1,))
        self.assert_no_durable_input()

    def test_partial_selection_returns_only_allowed_pages_and_preserves_coverage(self):
        self.page_count = 10
        original = self.item.downloads.create(state="complete", checkpoint=b"fictional")
        PageDecision.objects.create(attempt=original, page_count=10, sha256=sha256(BODY).hexdigest(),
                                    action="select", ranges=[[2, 2], [4, 4]], ocr_if_needed=True,
                                    decided_at=timezone.now(), refetch=self.attempt)
        self.request.permit = replace(self.permit, allowed_ranges=((4, 4),))
        self.run_delivery()
        self.assertEqual(self.raw_scopes, [((4,), True)])
        self.assertEqual([fragment.page for fragment in self.received[0]], [4])
        coverage = self.request.metadata["coverage"]
        validate_coverage(coverage)
        self.assertEqual((coverage["page_count"], coverage["pages_read"], coverage["partial"]), (10, 1, True))
        self.assertIn("Document coverage is partial", " ".join(self.request.limitations))
        self.assert_no_durable_input()

    def test_expired_or_revoked_ai_permission_requests_no_text(self):
        self.request.permit = replace(self.permit, expires_at=timezone.now() - timedelta(seconds=1))
        self.run_delivery()
        self.assertEqual(self.raw_scopes, [])
        self.assertEqual(self.received, [])
        self.assertEqual(self.contacts, [])
        self.assertIn("permission unavailable", " ".join(self.request.limitations))
        self.assert_no_durable_input()

    def test_expiry_during_window_blocks_further_reads(self):
        async def consume(window):
            self.received.append(await window.read())
            self.allowed = False
            self.assertEqual(await window.read(), ())
        self.request.consume = consume
        self.run_delivery()
        self.assertTrue(self.received[0])
        self.assert_no_durable_input()

    def test_revoked_origin_grant_blocks_redacted_text_inside_window(self):
        async def consume(window):
            await sync_to_async(revoke_permission)(company_id=self.company.pk, grant_id=self.grant.pk)
            self.assertEqual(await window.read(), ())
        self.request.consume = consume
        self.run_delivery()
        self.assert_no_durable_input()

    def test_missing_entity_review_or_ocr_permission_requests_no_text(self):
        self.request.redaction = RedactionPlan()
        self.request.permit = replace(self.permit, allow_ocr=False)
        self.run_delivery()
        self.assertEqual(self.raw_scopes, [])
        self.assertEqual(self.received, [])
        self.assert_no_durable_input()

    def test_total_excerpt_limit_is_enforced_across_many_authorized_pages(self):
        self.page_count = 9
        self.run_delivery()
        self.assertEqual(sum(len(fragment.text) for fragment in self.received[0]), 2000)
        self.assertTrue(all(len(fragment.text) <= 500 for fragment in self.received[0]))
        self.assertIn("character limit", " ".join(self.request.limitations))
        self.assert_no_durable_input()

    def test_wall_clock_expiry_inside_window_blocks_access(self):
        async def consume(window):
            self.received.append(await window.read())
            with patch("analysis.evidence.timezone.now", return_value=self.permit.expires_at):
                self.assertEqual(await window.read(), ())
        self.request.consume = consume
        self.run_delivery()
        self.assertTrue(self.received[0])
        self.assert_no_durable_input()

    def test_consumer_failure_is_sanitized_and_temporaries_and_window_are_closed(self):
        async def fail(window):
            self.windows.append(window)
            await window.read()
            raise RuntimeError(f"{TEXT_MARKER} {SECRET_MARKER}")
        self.request.consume = fail
        self.run_delivery()
        self.assertEqual(async_to_sync(self.windows[0].read)(), ())
        self.attempt.refresh_from_db()
        self.assertEqual(transfer_record(self.attempt)["workflow"]["cause"], "consumer_failed")
        self.assert_no_durable_input()

    def test_cancellation_closes_window_and_discards_redaction_map_and_temporaries(self):
        async def cancel(window):
            self.windows.append(window)
            await window.read()
            raise asyncio.CancelledError
        self.request.consume = cancel
        with self.assertRaises(asyncio.CancelledError):
            self.run_delivery()
        self.assertEqual(async_to_sync(self.windows[0].read)(), ())
        self.assertEqual(self.request.redaction.entities, ())
        self.assert_no_durable_input()

    def test_processing_failure_cannot_leak_exception_text_or_deliver_fragments(self):
        @asynccontextmanager
        async def broken_processor(response, *, attempt_id):
            class Staged:
                info = processing.DocumentInfo("pdf", 1, "ready")
                async def read_evidence(self, scope, consume):
                    raise OSError(f"{TEXT_MARKER} {SECRET_MARKER}")
            yield Staged()
        with (patch("content.downloads.open_download", self.response),
              patch("content.temporary.TemporaryFile", self.temporary),
              patch("content.services.inspect_response", broken_processor)):
            async_to_sync(services.process_delivery)(company_id=self.company.pk, attempt_id=self.attempt.pk,
                                                     evidence=self.request)
        self.assertEqual(self.received, [])
        self.assertIn("processing failed", " ".join(self.request.limitations))
        self.assertEqual(self.request.redaction.entities, ())
        self.assert_no_durable_input()

    def test_deleted_material_uses_only_indexed_evidence_and_never_redownloads(self):
        self.run_delivery()
        self.received.clear()
        with patch("httpx.Client.send") as synchronous, patch("httpx.AsyncClient.send") as asynchronous:
            async_to_sync(consume_indexed_evidence)(self.request, previous_attempt_id=self.attempt.pk)
            synchronous.assert_not_called()
            asynchronous.assert_not_called()
        self.assertEqual(self.request.metadata["coverage"]["basis"], "indexed_metadata")
        self.assertIn("Temporary content was deleted", " ".join(self.request.limitations))
        self.assertEqual(self.item.downloads.count(), 1)
        self.assert_no_durable_input()

    def test_authorized_indexed_metadata_is_delivered_without_a_download_or_text_cache(self):
        observation = self.provenance.observation
        observation.name = "An intentionally public registry contract for company review"
        observation.save(update_fields=["name"])
        with patch("httpx.Client.send") as synchronous, patch("httpx.AsyncClient.send") as asynchronous:
            async_to_sync(consume_indexed_evidence)(self.request)
            synchronous.assert_not_called()
            asynchronous.assert_not_called()
        self.assertEqual(self.received[0][0].page, None)
        self.assertIn("public registry contract", self.received[0][0].text)
        self.assertIsNone(self.request.metadata["indexed"]["published_at"])
        self.assertTrue(self.request.metadata["indexed"]["observed_at"].endswith("+00:00"))
        self.assertEqual(async_to_sync(self.windows[0].read)(), ())
        self.assert_no_durable_input()

    def test_wrong_company_identity_never_receives_text(self):
        self.request.permit = replace(self.permit, company_id=self.company.pk + 100)
        self.run_delivery()
        self.assertEqual(self.received, [])
        self.assertEqual(self.raw_scopes, [])
        self.assert_no_durable_input()

    def test_persistent_metadata_projection_drops_unexpected_text_fields(self):
        self.attempt.state = "complete"
        self.attempt.save(update_fields=["state"])
        services._save_workflow(self.attempt, state="complete", cause="complete", coverage={
            "pages_read": 1, "text": TEXT, "evidence_pages": [{"text": TEXT}],
            "pages": [{"number": 1, "cause": "read", "method": "native", "quality": None, "text": TEXT}],
        })
        self.assertNotIn(TEXT_MARKER, bytes(self.attempt.checkpoint).decode())
        self.assert_no_durable_input()

    @skipUnless(os.environ.get("VAMPAMAX_TEST_PROCESSOR") == "1", "requires isolated processor sockets")
    def test_real_processor_evidence_bridge_keeps_text_out_of_database_and_removes_artifacts(self):
        fixture = Path(__file__).parents[1] / "processor/tests/fixtures/mixed.pdf"
        data = fixture.read_bytes()
        @asynccontextmanager
        async def response(url, *, authorize_contact, deadline):
            self.assertTrue(await authorize_contact(url))
            yield LocalBody(data)
        with patch.object(self, "response", response):
            self.run_delivery(real=True)
        self.assertEqual(len(self.received), 1)
        # This fixture contains only short labels: do not turn them into a full
        # document export or a context-free half-label. Keep coverage instead.
        self.assertEqual(self.received[0], ())
        self.assertIn("omitted", " ".join(self.request.limitations))
        coverage = self.request.metadata["coverage"]
        self.assertEqual((coverage["page_count"], coverage["pages_read"], coverage["partial"]), (3, 2, True))
        self.assertEqual([page["method"] for page in coverage["pages"]], ["native", "ocr", "ocr"])
        self.assertEqual(async_to_sync(self.windows[0].read)(), ())
        self.assert_no_durable_input()

    @skipUnless(os.environ.get("VAMPAMAX_TEST_PROCESSOR") == "1", "requires isolated processor sockets")
    def test_real_processor_selected_marker_pages_are_redacted_and_discarded(self):
        data = fictional_pdf([TEXT if number in (2, 4) else "UNSELECTED_612_MARKER must never leave the processor."
                              for number in range(1, 11)])
        original = self.item.downloads.create(state="complete", checkpoint=b"fictional")
        PageDecision.objects.create(attempt=original, page_count=10, sha256=sha256(data).hexdigest(),
                                    action="select", ranges=[[2, 2], [4, 4]], ocr_if_needed=False,
                                    decided_at=timezone.now(), refetch=self.attempt)
        self.request.permit = replace(self.permit, allowed_ranges=((2, 2), (4, 4)), allow_ocr=False)
        @asynccontextmanager
        async def response(url, *, authorize_contact, deadline):
            self.assertTrue(await authorize_contact(url))
            yield LocalBody(data)
        with patch.object(self, "response", response):
            self.run_delivery(real=True)
        self.assertEqual(len(self.received), 1)
        self.assertEqual([fragment.page for fragment in self.received[0]], [2, 4])
        for fragment in self.received[0]:
            self.assertIn("[PERSON_1]", fragment.text)
            self.assertNotIn(SECRET_MARKER, fragment.text)
            self.assertNotIn("UNSELECTED_612_MARKER", fragment.text)
        validate_coverage(self.request.metadata["coverage"])
        self.assert_no_durable_input()
