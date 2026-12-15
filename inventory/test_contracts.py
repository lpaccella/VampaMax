from dataclasses import replace
from datetime import UTC, datetime

from django.test import SimpleTestCase

from companies.models import Source

from .connectors.contracts import (
    NormalizedReference,
    PageCoverage,
    PageReason,
    PageReasonCode,
    PageRequest,
    PageResult,
    StorageLocation,
)


class PageContractTests(SimpleTestCase):
    def setUp(self):
        self.request = PageRequest(
            source_id=Source.GRAYHATWARFARE.value,
            effective_query=' "Bruma Nácar" "guía pública" ',
            position=0,
        )
        self.reference = NormalizedReference(
            name="ficha-21.txt",
            storage=StorageLocation(
                storage_type="aws",
                bucket="bruma-archivo-ejemplo",
                path="Guías/Ficha-21.txt",
            ),
            provider_id="record-21",
            provider_bucket_id="bucket-1",
            size_bytes=42,
            modified_at=datetime(2026, 11, 12, 9, tzinfo=UTC),
        )

    def test_page_with_continuation_preserves_the_effective_request(self):
        result = PageResult(
            request=self.request,
            coverage=PageCoverage.PARTIAL,
            references=(self.reference,),
            next_position=1,
        )

        self.assertEqual(result.coverage, PageCoverage.PARTIAL)
        self.assertEqual(result.request.source_id, "grayhatwarfare")
        self.assertEqual(result.request.effective_query, ' "Bruma Nácar" "guía pública" ')
        self.assertEqual(result.request.position, 0)
        self.assertEqual(result.next_position, 1)
        self.assertEqual(result.references, (self.reference,))
        self.assertIsNone(result.reason)

    def test_final_page_keeps_reported_modification_separate_from_publication(self):
        result = PageResult(
            request=replace(self.request, position=1),
            coverage=PageCoverage.COMPLETE,
            references=(self.reference,),
        )

        self.assertEqual(result.coverage, PageCoverage.COMPLETE)
        self.assertEqual(result.references[0].storage.path, "Guías/Ficha-21.txt")
        self.assertEqual(result.references[0].modified_at, datetime(2026, 11, 12, 9, tzinfo=UTC))
        self.assertIsNone(result.references[0].published_at)
        self.assertIsNone(result.next_position)
        self.assertIsNone(result.reason)

    def test_valid_empty_page_is_a_successful_end(self):
        result = PageResult(request=self.request, coverage=PageCoverage.EMPTY)

        self.assertEqual(result.coverage, PageCoverage.EMPTY)
        self.assertEqual(result.references, ())
        self.assertIsNone(result.next_position)
        self.assertIsNone(result.reason)

    def test_restricted_page_keeps_usable_references_and_plan_reason(self):
        reason = PageReason(code=PageReasonCode.PLAN_LIMIT, detail="Example plan result cap.")
        result = PageResult(
            request=self.request,
            coverage=PageCoverage.RESTRICTED,
            references=(self.reference,),
            reason=reason,
        )

        self.assertEqual(result.coverage, PageCoverage.RESTRICTED)
        self.assertEqual(result.references, (self.reference,))
        self.assertEqual(result.reason.code, PageReasonCode.PLAN_LIMIT)
        self.assertEqual(result.reason.detail, "Example plan result cap.")
        self.assertIsNone(result.next_position)

    def test_failed_page_preserves_received_position_and_retry_hint(self):
        reason = PageReason(
            code=PageReasonCode.RATE_LIMITED,
            detail="Temporary request rate limit.",
            http_status=429,
            retry_after_seconds=120,
        )
        result = PageResult(
            request=replace(self.request, position=4), coverage=PageCoverage.FAILED, reason=reason
        )

        self.assertEqual(result.coverage, PageCoverage.FAILED)
        self.assertEqual(result.request.position, 4)
        self.assertEqual(result.reason, reason)
        self.assertEqual(result.references, ())
        self.assertIsNone(result.next_position)

    def test_cursor_can_continue_without_references_on_this_page(self):
        request = PageRequest(
            source_id=Source.GITHUB.value,
            effective_query="Ficha-17",
            position=None,
        )
        result = PageResult(request=request, coverage=PageCoverage.PARTIAL, next_position="page-2")

        self.assertIsNone(result.request.position)
        self.assertEqual(result.next_position, "page-2")
        self.assertEqual(result.references, ())

    def test_partial_page_rejects_missing_empty_repeated_or_backwards_position(self):
        for current, following in ((0, None), (None, ""), ("page-2", "page-2"), (4, 3)):
            with self.subTest(current=current, following=following):
                with self.assertRaises(ValueError):
                    PageResult(
                        request=replace(self.request, position=current),
                        coverage=PageCoverage.PARTIAL,
                        next_position=following,
                    )

    def test_rejects_inconsistent_page_results(self):
        reason = PageReason(code=PageReasonCode.INVALID_RESPONSE, detail="Invalid page structure.")
        cases = (
            (PageCoverage.COMPLETE, {}),
            (PageCoverage.COMPLETE, {"references": (self.reference,), "next_position": 1}),
            (PageCoverage.EMPTY, {"references": (self.reference,)}),
            (PageCoverage.EMPTY, {"reason": reason}),
            (PageCoverage.RESTRICTED, {}),
            (PageCoverage.RESTRICTED, {"reason": reason, "next_position": 1}),
            (PageCoverage.FAILED, {}),
            (PageCoverage.FAILED, {"reason": reason, "references": (self.reference,)}),
        )
        for coverage, fields in cases:
            with self.subTest(coverage=coverage, fields=fields):
                with self.assertRaises(ValueError):
                    PageResult(request=self.request, coverage=coverage, **fields)
