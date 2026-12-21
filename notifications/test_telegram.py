"""Fictional sendMessage exchanges, without a database or network."""

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from unittest.mock import patch

import httpx
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, override_settings

from .config import SenderConfig
from .messages import NotificationMessage
from .models import DeliveryError, DeliveryResult, EventKind, NotificationEvent
from .telegram import TelegramResult, send_message
from .test_fixtures import DeliveryTransport


HOST = "inbox.private.example"
ORIGIN = f"https://{HOST}"
CHAT = 761298341
TOKEN = "123456:fictional_bot-key"


@override_settings(TELEGRAM_ALLOWED_HOST=HOST, TELEGRAM_PRIVATE_ORIGIN=ORIGIN)
class TelegramTests(SimpleTestCase):
    def setUp(self):
        self.config = SenderConfig(origin=ORIGIN, chat_id=CHAT, token=TOKEN)
        self.message = NotificationMessage(NotificationEvent(kind=EventKind.BUDGET))
        for target in ("socket.socket.connect", "socket.getaddrinfo", "notifications.config._read_token"):
            self.enterContext(patch(target, side_effect=AssertionError("Unexpected external access")))

    def assert_private(self, value):
        rendered = repr(value)
        for marker in (TOKEN, "fictional_bot-key", str(CHAT), HOST, self.message.text, "Analysis budget"):
            if marker in rendered:
                self.fail("A private Telegram value escaped the adapter.")

    def exchange(self, status=200, *, payload=None, headers=None, error=None):
        calls = 0

        def respond(request):
            nonlocal calls
            calls += 1
            if error:
                raise error(f"{request.url} {request.content!r}")
            if payload is None:
                return httpx.Response(status, content=TOKEN.encode(), headers=headers)
            return httpx.Response(status, json=payload, headers=headers)

        with httpx.Client(transport=httpx.MockTransport(respond), trust_env=False,
                          follow_redirects=True) as client:
            with self.assertNoLogs("httpx", level="DEBUG"):
                result = send_message(config=self.config, message=self.message, client=client)
        self.assertEqual(calls, 1)
        self.assert_private(asdict(result))
        return result

    def test_exact_request_overrides_client_defaults_and_accepts_receipt(self):
        checks = []

        def respond(request):
            checks.append({
                "method": request.method == "POST",
                "url": str(request.url) == f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                "host": request.headers["host"] == "api.telegram.org",
                "content_type": request.headers["content-type"] == "application/json",
                "auth": "authorization" not in request.headers and "cookie" not in request.headers,
                "body": json.loads(request.content) == {
                    "chat_id": CHAT, "text": self.message.text,
                    "link_preview_options": {"is_disabled": True},
                },
                "timeout": request.extensions["timeout"] == dict.fromkeys(("connect", "read", "write", "pool"), 10.0),
            })
            return httpx.Response(200, json={"ok": True, "result": {
                "message_id": 17, "chat": {"type": "private", "id": CHAT}, "text": self.message.text,
            }})

        with httpx.Client(transport=httpx.MockTransport(respond), trust_env=False, timeout=None,
                          base_url="https://other.example", params={"extra": "ignored"},
                          cookies={"session": "ignored"}, auth=("ignored", "ignored")) as client:
            result = send_message(config=self.config, message=self.message, client=client)
            self.assertFalse(client.is_closed)
        self.assertEqual(len(checks), 1)
        self.assertTrue(all(checks[0].values()), checks[0])
        self.assertEqual(result, TelegramResult(DeliveryResult.ACCEPTED, message_id=17))
        self.assert_private(asdict(result))

    def test_existing_fictional_transport_returns_only_the_receipt(self):
        transport = DeliveryTransport()
        with httpx.Client(transport=transport, trust_env=False) as client:
            result = send_message(config=self.config, message=self.message, client=client)
        self.assertEqual(transport.attempts, 1)
        self.assertEqual(result, TelegramResult(DeliveryResult.ACCEPTED, message_id=1))

    def test_invalid_inputs_never_reach_transport_or_expose_values(self):
        transport = DeliveryTransport()
        with httpx.Client(transport=transport, trust_env=False) as client:
            for chat in (-CHAT, 0, True, None, str(CHAT), "@channel"):
                with self.assertRaises(ValidationError) as raised:
                    send_message(config=replace(self.config, chat_id=chat), message=self.message, client=client)
                self.assert_private(raised.exception)
            for token in ("", None, TOKEN + "/other", TOKEN + "?x", TOKEN + "#", TOKEN + "\n"):
                with self.assertRaises(ValueError) as raised:
                    send_message(config=replace(self.config, token=token), message=self.message, client=client)
                self.assert_private(raised.exception)
            for changes in ({"config": None}, {"message": self.message.text}, {"client": None}):
                inputs = dict(config=self.config, message=self.message, client=client)
                with self.assertRaises(ValueError) as raised:
                    send_message(**(inputs | changes))
                self.assert_private(raised.exception)
        self.assertEqual(transport.attempts, 0)

    def test_explicit_refusal_and_access_denials_are_final(self):
        for status in (200, 400, 401, 403):
            with self.subTest(status=status):
                result = self.exchange(status, payload={"ok": False, "description": TOKEN})
                self.assertEqual(result, TelegramResult(DeliveryResult.REJECTED, DeliveryError.REJECTED))
        for status in (401, 403):
            self.assertEqual(self.exchange(status), TelegramResult(DeliveryResult.REJECTED, DeliveryError.REJECTED))

    def test_rate_limit_reports_longest_valid_wait_without_retrying(self):
        for status, delay, header, expected in (
            (429, 17, None, 17), (429, 17, "35", 35), (200, 35, "17", 35),
            (429, True, "12", 12), (429, -1, TOKEN, None), (429, "17", None, None),
        ):
            with self.subTest(status=status, expected=expected):
                result = self.exchange(status, payload={
                    "ok": False, "error_code": 429, "parameters": {"retry_after": delay},
                }, headers={"Retry-After": header} if header else {})
                self.assertEqual(result, TelegramResult(
                    DeliveryResult.REJECTED, DeliveryError.RATE_LIMITED, retry_after_seconds=expected,
                ))

    def test_http_date_wait_rounds_up_in_utc_even_without_json(self):
        now = datetime(2026, 12, 20, 12, 0, 0, 500000, tzinfo=UTC)
        with patch("notifications.telegram.datetime") as clock:
            clock.now.return_value = now
            result = self.exchange(429, headers={"Retry-After": format_datetime(now + timedelta(seconds=31))})
        clock.now.assert_called_once_with(UTC)
        self.assertEqual(result, TelegramResult(
            DeliveryResult.REJECTED, DeliveryError.RATE_LIMITED, retry_after_seconds=31,
        ))

    def test_server_failures_are_uncertain_even_with_apparent_rejection_or_receipt(self):
        for status in (500, 502, 503):
            for payload in (None, {"ok": False, "error_code": 429}, {"ok": True, "result": {"message_id": 17}}):
                result = self.exchange(status, payload=payload, headers={"Retry-After": "30"})
                self.assertEqual(result, TelegramResult(DeliveryResult.UNCERTAIN, DeliveryError.SERVER_ERROR))

    def test_redirect_is_never_followed_even_when_client_would_follow_it(self):
        result = self.exchange(307, headers={"Location": "https://other.example/collect"})
        self.assertEqual(result, TelegramResult(DeliveryResult.UNCERTAIN, DeliveryError.INVALID_RESPONSE))

    def test_conflicting_signals_never_confirm_delivery_or_allow_a_retry(self):
        for status, ok in ((429, False), (429, True), (200, True), (200, False)):
            with self.subTest(status=status, ok=ok):
                result = self.exchange(status, payload={
                    "ok": ok, "error_code": 429, "parameters": {"retry_after": 15},
                    "result": {"message_id": 17},
                })
                self.assertEqual(result, TelegramResult(DeliveryResult.UNCERTAIN, DeliveryError.INVALID_RESPONSE))

    def test_incomplete_malformed_or_mismatched_receipts_are_uncertain(self):
        payloads = [None, [], {}, {"ok": True}, {"ok": True, "result": []}, {"ok": True, "result": {}},
                    {"ok": 1, "result": {"message_id": 1}}, {"result": {"message_id": 1}}]
        payloads.extend({"ok": True, "result": {"message_id": value}}
                        for value in (True, None, 0, -1, 2**63, 1.0, "17", TOKEN))
        payloads.extend({"ok": True, "result": {"message_id": 17, "chat": value}}
                        for value in (None, {}, {"type": "private", "id": CHAT + 1},
                                      {"type": "group", "id": CHAT}))
        for index, payload in enumerate(payloads):
            with self.subTest(index=index):
                self.assertEqual(self.exchange(payload=payload),
                                 TelegramResult(DeliveryResult.UNCERTAIN, DeliveryError.INVALID_RESPONSE))

    def test_transport_exceptions_never_escape_or_retry(self):
        for error, result, code in (
            (httpx.PoolTimeout, DeliveryResult.NOT_SENT, DeliveryError.TIMEOUT_BEFORE_SEND),
            (httpx.ConnectTimeout, DeliveryResult.NOT_SENT, DeliveryError.TIMEOUT_BEFORE_SEND),
            (httpx.ConnectError, DeliveryResult.NOT_SENT, DeliveryError.CONNECTION_FAILED),
            (httpx.ReadTimeout, DeliveryResult.UNCERTAIN, DeliveryError.TIMEOUT),
            (httpx.WriteTimeout, DeliveryResult.UNCERTAIN, DeliveryError.TIMEOUT),
            (httpx.ReadError, DeliveryResult.UNCERTAIN, DeliveryError.TRANSPORT_ERROR),
            (RuntimeError, DeliveryResult.UNCERTAIN, DeliveryError.TRANSPORT_ERROR),
        ):
            with self.subTest(error=error):
                self.assertEqual(self.exchange(error=error), TelegramResult(result, code))

    def test_raw_log_records_are_private_and_unrelated_traffic_remains_visible(self):
        logger = logging.getLogger("httpx")
        trace = logging.getLogger("httpcore.http11")

        def respond(request):
            trace.debug("Request %s %r", request.url, request.content)
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(logger.info, "Independent request").result(timeout=5)
            return httpx.Response(200, json={"ok": False, "description": TOKEN},
                                  extensions={"reason_phrase": TOKEN.encode()})

        with httpx.Client(transport=httpx.MockTransport(respond), trust_env=False) as client:
            with self.assertLogs(level="DEBUG") as logs:
                result = send_message(config=self.config, message=self.message, client=client)
                logger.info("After response")
                timeout = self.exchange(error=httpx.ReadTimeout)
                trace.debug("After timeout")
        self.assertEqual(result.error_code, DeliveryError.REJECTED)
        self.assertEqual(timeout.error_code, DeliveryError.TIMEOUT)
        self.assertEqual([r.getMessage() for r in logs.records],
                         ["Independent request", "After response", "After timeout"])
        self.assert_private(logs.output)
        self.assert_private([vars(record) for record in logs.records])
