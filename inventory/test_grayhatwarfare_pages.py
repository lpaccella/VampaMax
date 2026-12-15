import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import httpx
from django.test import SimpleTestCase

from companies.models import Source

from .connectors.contracts import PageCoverage, PageReasonCode, PageRequest, StorageLocation
from .connectors.grayhatwarfare import normalize_page, read_page


class GrayHatWarfarePageTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        path = Path(__file__).with_name("fixtures") / "grayhatwarfare_pages.json"
        cls.pages = json.loads(path.read_text(encoding="utf-8"))

    def setUp(self):
        self.request = PageRequest(
            source_id=Source.GRAYHATWARFARE,
            effective_query=' "Bruma Nácar" "guía pública" ',
            position=0,
        )

    def test_reads_two_pages_preserving_order_and_advancing_by_the_returned_file_count(self):
        offsets = []

        def respond(request):
            position = request.url.params["start"]
            offsets.append(position)
            self.assertEqual(request.url.params["keywords"], self.request.effective_query)
            self.assertEqual(request.url.params["limit"], "3")
            return httpx.Response(200, json=self.pages[{"0": "first", "2": "last"}[position]])

        transport = httpx.MockTransport(respond)
        first = read_page(self.request, token="fictional-token", limit=3, transport=transport)

        self.assertIs(first.request, self.request)
        self.assertEqual(offsets, ["0"])
        self.assertEqual(first.coverage, PageCoverage.PARTIAL)
        self.assertEqual(first.next_position, 2)
        self.assertIsNone(first.reason)
        self.assertEqual(
            [reference.name for reference in first.references], ["Ficha-21.txt", "Ficha-22.txt"]
        )

        last_request = replace(self.request, position=first.next_position)
        last = read_page(last_request, token="fictional-token", limit=3, transport=transport)

        self.assertIs(last.request, last_request)
        self.assertEqual(offsets, ["0", "2"])
        self.assertEqual(last.coverage, PageCoverage.COMPLETE)
        self.assertEqual([reference.name for reference in last.references], ["Ficha-23.txt"])
        self.assertIsNone(last.next_position)
        self.assertIsNone(last.reason)

    def test_preserves_storage_identity_and_keeps_modification_separate_from_publication(self):
        page = normalize_page(self.request, self.pages["first"], limit=3)
        first, second = page.references

        self.assertEqual(
            first.storage,
            StorageLocation(
                storage_type="aws",
                bucket="bruma-indice-ejemplo",
                path="Guías/Con Espacios/Ficha-21.txt",
            ),
        )
        self.assertEqual(
            (first.provider_id, first.provider_bucket_id, first.size_bytes), ("2101", "00421", 42)
        )
        self.assertEqual(first.modified_at, datetime(2026, 11, 12, 9, tzinfo=UTC))
        self.assertIs(first.modified_at.tzinfo, UTC)
        self.assertIsNone(first.published_at)
        self.assertIsNone(first.captured_at)
        self.assertIsNone(first.publisher)
        self.assertIsNone(first.url)
        self.assertEqual(first.attribution_evidence, ())
        self.assertEqual(
            (second.provider_id, second.provider_bucket_id, second.size_bytes), ("02102", "422", 0)
        )
        self.assertIsNone(second.modified_at)

    def test_keeps_the_reported_url_and_exact_path_as_metadata(self):
        url = "https://objects.example/Guías/Ficha%20de%20prueba.txt"
        path = " /Guías//Ficha de prueba.txt "
        row = dict(self.pages["last"]["files"][0], url=url, fullPath=path)
        payload = {"meta": {"results": 1}, "files": [row]}

        page = normalize_page(self.request, payload, limit=1)

        self.assertEqual(page.coverage, PageCoverage.COMPLETE)
        self.assertEqual(page.references[0].url, url)
        self.assertEqual(page.references[0].storage.path, path)

    def test_treats_unusable_optional_metadata_as_unknown(self):
        row = dict(
            self.pages["last"]["files"][0],
            id=True,
            bucketId={},
            size=2**63,
            lastModified=10**30,
        )
        page = normalize_page(self.request, {"meta": {"results": 1}, "files": [row]}, limit=1)

        self.assertEqual(page.coverage, PageCoverage.COMPLETE)
        reference = page.references[0]
        self.assertIsNone(reference.provider_id)
        self.assertIsNone(reference.provider_bucket_id)
        self.assertIsNone(reference.size_bytes)
        self.assertIsNone(reference.modified_at)

    def test_returns_empty_when_the_reported_results_are_exhausted(self):
        for offset, total in ((0, 0), (3, 3), (4, 3)):
            with self.subTest(offset=offset, total=total):
                request = replace(self.request, position=offset)
                payload = dict(self.pages["empty"], query={"start": offset}, meta={"results": total})
                page = normalize_page(request, payload, limit=3)

                self.assertIs(page.request, request)
                self.assertEqual(page.coverage, PageCoverage.EMPTY)
                self.assertEqual(page.references, ())
                self.assertIsNone(page.next_position)
                self.assertIsNone(page.reason)

    def test_preserves_a_reported_plan_limit_even_when_the_count_looks_final(self):
        for fixture, names in (("restricted", ["Ficha-24.txt"]), ("restricted_empty", [])):
            with self.subTest(fixture=fixture):
                page = normalize_page(self.request, self.pages[fixture], limit=3)

                self.assertEqual(page.coverage, PageCoverage.RESTRICTED)
                self.assertEqual([reference.name for reference in page.references], names)
                self.assertIsNone(page.next_position)
                self.assertEqual(page.reason.code, PageReasonCode.PLAN_LIMIT)
                self.assertEqual(page.reason.http_status, 200)

    def test_an_unclassified_notice_blocks_completion_without_copying_provider_text(self):
        marker = "private-example-text"
        payload = dict(self.pages["empty"], meta={"results": 0, "notice": marker})
        page = normalize_page(self.request, payload, limit=3)

        self.assert_blocked(page, PageReasonCode.UNKNOWN)
        self.assertIn("notice", page.reason.detail)
        self.assertNotIn(marker, page.reason.detail)

    def test_inconsistent_response_never_confirms_references_or_progress(self):
        first = self.pages["first"]
        rows = first["files"]
        for payload, reason in (
            (self.pages["invalid_count"], "result count"),
            ({"meta": {"results": 0}}, "meta and files"),
            (dict(first, query={"start": 1}), "requested offset"),
            (dict(first, meta={"results": 1}), "file count"),
            (dict(first, meta={"results": 3, "notice": []}), "coverage notice"),
            (dict(first, files=[rows[0], dict(rows[1], fullPath="")]), "storage identity"),
        ):
            with self.subTest(reason=reason):
                page = normalize_page(self.request, payload, limit=3)

                self.assertIs(page.request, self.request)
                self.assert_blocked(page, PageReasonCode.INVALID_RESPONSE)
                self.assertIn(reason, page.reason.detail)

        page = normalize_page(self.request, first, limit=1)
        self.assert_blocked(page, PageReasonCode.INVALID_RESPONSE)
        self.assertIn("file count", page.reason.detail)

    def test_empty_page_before_the_reported_end_does_not_repeat_the_offset(self):
        request = replace(self.request, position=2)
        page = normalize_page(request, self.pages["no_progress"], limit=3)

        self.assertIs(page.request, request)
        self.assert_blocked(page, PageReasonCode.INVALID_RESPONSE)
        self.assertIn("no files before the reported end", page.reason.detail)

    def test_preserves_references_at_the_technical_offset_limit(self):
        request = replace(self.request, position=999_999)
        payload = self.pages["offset_limit"]
        restricted = normalize_page(request, payload, limit=1)
        final = normalize_page(request, dict(payload, meta={"results": 1_000_000}), limit=1)

        self.assertEqual(restricted.coverage, PageCoverage.RESTRICTED)
        self.assertIsNone(restricted.next_position)
        self.assertEqual(restricted.reason.code, PageReasonCode.UNKNOWN)
        self.assertIn("offset pagination limit", restricted.reason.detail)
        self.assertEqual(restricted.references, final.references)
        self.assertEqual(final.coverage, PageCoverage.COMPLETE)
        self.assertIsNone(final.reason)

    def test_preserves_http_reasons_and_retry_hint_for_the_original_request(self):
        request = replace(self.request, position=2)
        for status, coverage, code, retry_after in (
            (403, PageCoverage.RESTRICTED, PageReasonCode.ACCESS_DENIED, None),
            (429, PageCoverage.FAILED, PageReasonCode.RATE_LIMITED, 120),
            (503, PageCoverage.FAILED, PageReasonCode.TRANSIENT_ERROR, 120),
        ):
            with self.subTest(status=status):
                def respond(outgoing):
                    return httpx.Response(status, headers={"Retry-After": "120"})

                page = read_page(
                    request, token="fictional-token", limit=3, transport=httpx.MockTransport(respond)
                )

                self.assertIs(page.request, request)
                self.assertEqual(page.coverage, coverage)
                self.assertEqual(page.references, ())
                self.assertIsNone(page.next_position)
                self.assertEqual(page.reason.code, code)
                self.assertEqual(page.reason.http_status, status)
                self.assertEqual(page.reason.retry_after_seconds, retry_after)

    def assert_blocked(self, page, code):
        self.assertEqual(page.coverage, PageCoverage.FAILED)
        self.assertEqual(page.references, ())
        self.assertIsNone(page.next_position)
        self.assertEqual(page.reason.code, code)
        self.assertEqual(page.reason.http_status, 200)
