from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import patch

import httpx
from django.test import SimpleTestCase

from companies.models import Source

from .connectors.contracts import PageReasonCode, PageRequest
from .connectors.grayhatwarfare import GrayHatWarfareHTTPError, read_metadata_page


class GrayHatWarfareHTTPTests(SimpleTestCase):
    def setUp(self):
        self.request = PageRequest(
            source_id=Source.GRAYHATWARFARE,
            effective_query=' "Bruma Nácar" "guía pública" & notas ',
            position=0,
        )
        self.token = "fictional-stage-3-token"

    def test_reads_one_metadata_page_with_literal_query_and_bearer_authentication(self):
        payload = {"meta": {"results": 1}, "files": [{"filename": "Ficha-21.txt"}]}
        requests = []

        def respond(request):
            requests.append(request)
            return httpx.Response(200, json=payload)

        with self.assertLogs("httpx", level="INFO") as logs:
            result = read_metadata_page(
                replace(self.request, position=5),
                token=self.token,
                limit=3,
                buckets="bruma-archivo.example",
                transport=httpx.MockTransport(respond),
            )

        self.assertEqual(result, payload)
        self.assertEqual(len(requests), 1)
        request = requests[0]
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.content, b"")
        self.assertEqual(request.url.scheme, "https")
        self.assertEqual(request.url.host, "buckets.grayhatwarfare.com")
        self.assertEqual(request.url.path, "/api/v2/files")
        self.assertEqual(
            dict(request.url.params),
            {
                "keywords": self.request.effective_query,
                "start": "5",
                "limit": "3",
                "buckets": "bruma-archivo.example",
            },
        )
        self.assertEqual(request.headers["Authorization"], f"Bearer {self.token}")
        self.assertEqual(request.headers["Accept"], "application/json")
        self.assertEqual(
            request.extensions["timeout"],
            {"connect": 10.0, "read": 10.0, "write": 10.0, "pool": 10.0},
        )
        self.assertNotIn(self.token, str(request.url))
        self.assertNotIn(self.token, "\n".join(logs.output))

    def test_sends_the_initial_offset_without_an_unspecified_bucket_filter(self):
        def respond(request):
            self.assertEqual(request.url.params["start"], "0")
            self.assertNotIn("buckets", request.url.params)
            return httpx.Response(200, json={"meta": {"results": 0}, "files": []})

        result = read_metadata_page(
            self.request, token=self.token, limit=1, transport=httpx.MockTransport(respond)
        )

        self.assertEqual(result, {"meta": {"results": 0}, "files": []})

    def test_rejects_redirects_without_reading_the_destination(self):
        for location in (
            "/api/v2/files?start=1",
            f"https://objects.example/file?signature={self.token}",
            "https://[invalid",
        ):
            with self.subTest(location=location):
                reason = self.assert_read_error(
                    lambda request: httpx.Response(307, headers={"Location": location}),
                    PageReasonCode.INVALID_RESPONSE,
                    status=307,
                )
                self.assertNotIn(location, reason.detail)

    def test_classifies_http_errors_and_preserves_a_numeric_retry_hint(self):
        for status, code, retry_after in (
            (401, PageReasonCode.ACCESS_DENIED, None),
            (403, PageReasonCode.ACCESS_DENIED, None),
            (429, PageReasonCode.RATE_LIMITED, 120),
            (503, PageReasonCode.TRANSIENT_ERROR, 120),
            (400, PageReasonCode.UNKNOWN, None),
            (206, PageReasonCode.INVALID_RESPONSE, None),
        ):
            with self.subTest(status=status):
                self.assert_read_error(
                    lambda request: httpx.Response(
                        status, headers={"Retry-After": "120"}, text=self.token
                    ),
                    code,
                    status=status,
                    retry_after=retry_after,
                )

    def test_converts_http_date_retry_hint_and_ignores_invalid_values(self):
        with patch("inventory.connectors.grayhatwarfare.datetime") as clock:
            clock.now.return_value = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
            for value, seconds in (
                ("Mon, 30 Nov 2026 12:00:15 GMT", 15),
                ("Mon, 30 Nov 2026 11:59:59 GMT", 0),
                (self.token, None),
                ("-1", None),
            ):
                with self.subTest(seconds=seconds):
                    self.assert_read_error(
                        lambda request: httpx.Response(503, headers={"Retry-After": value}),
                        PageReasonCode.TRANSIENT_ERROR,
                        status=503,
                        retry_after=seconds,
                    )

    def test_sanitizes_transport_exceptions(self):
        for error_type, code, detail in (
            (httpx.ReadTimeout, PageReasonCode.TRANSIENT_ERROR, "timed out"),
            (httpx.ConnectError, PageReasonCode.TRANSIENT_ERROR, "during transport"),
            (httpx.DecodingError, PageReasonCode.INVALID_RESPONSE, "unreadable"),
        ):
            with self.subTest(error_type=error_type):
                def respond(request):
                    raise error_type(f"Transport detail with {self.token}", request=request)

                reason = self.assert_read_error(respond, code)
                self.assertIn(detail, reason.detail)

    def test_rejects_invalid_json_and_non_object_payloads(self):
        for body in (f'{{"error": "{self.token}"'.encode(), b"\xff", b"[]", b"null"):
            self.assert_read_error(
                lambda request: httpx.Response(200, content=body),
                PageReasonCode.INVALID_RESPONSE,
                status=200,
            )

    def test_rejects_invalid_offset_limit_source_and_token_before_transport(self):
        def respond(request):
            self.fail("An invalid page request reached the transport.")

        for request, limit, token in (
            (replace(self.request, source_id=Source.GITHUB), 1, self.token),
            (replace(self.request, position="cursor"), 1, self.token),
            (replace(self.request, position=None), 1, self.token),
            (replace(self.request, position=-1), 1, self.token),
            (replace(self.request, position=True), 1, self.token),
            (replace(self.request, position=1_000_000), 1, self.token),
            (self.request, 0, self.token),
            (self.request, 1001, self.token),
            (self.request, True, self.token),
            (self.request, 1, ""),
            (self.request, 1, f"{self.token}\r\n"),
        ):
            with self.assertRaises(ValueError) as caught:
                read_metadata_page(
                    request, token=token, limit=limit, transport=httpx.MockTransport(respond)
                )
            self.assertNotIn(self.token, str(caught.exception))

    def assert_read_error(self, respond, code, *, status=None, retry_after=None):
        requests = []

        def record_request(request):
            requests.append(request)
            return respond(request)

        with self.assertRaises(GrayHatWarfareHTTPError) as caught:
            read_metadata_page(
                self.request,
                token=self.token,
                limit=1,
                transport=httpx.MockTransport(record_request),
            )

        error = caught.exception
        self.assertEqual(len(requests), 1)
        self.assertEqual(error.reason.code, code)
        self.assertEqual(error.reason.http_status, status)
        self.assertEqual(error.reason.retry_after_seconds, retry_after)
        self.assertNotIn(self.token, str(error))
        self.assertNotIn(self.token, repr(error.reason))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)
        return error.reason
