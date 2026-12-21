"""One Telegram exchange. The caller owns authorization, attempts and scheduling."""

import logging
import re
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from math import ceil

import httpx
from django.views.decorators.debug import sensitive_variables

from .config import SenderConfig
from .messages import NotificationMessage
from .models import DeliveryError, DeliveryResult, _validate_chat_id


_TIMEOUT = httpx.Timeout(10.0)
_sending = ContextVar("telegram_sending", default=False)


@dataclass(frozen=True, slots=True)
class TelegramResult:
    """Only fields suitable for settling an attempt, never the HTTP exchange."""

    result: DeliveryResult
    error_code: DeliveryError | str = ""
    message_id: int | None = None
    retry_after_seconds: int | None = None


def _allow_http_record(record):
    return not _sending.get()


def _protect_http_logs():
    # HTTPX logs the token-bearing URL at INFO. HTTP Core traces can also
    # include response headers or exceptions. Filter at the emitting loggers
    # before any handler sees the raw arguments. addFilter is idempotent;
    # concurrent requests in other contexts keep their normal logging.
    for name in ("httpx", "httpcore", "httpcore.connection", "httpcore.http11",
                 "httpcore.http2", "httpcore.proxy", "httpcore.socks"):
        logging.getLogger(name).addFilter(_allow_http_record)


@sensitive_variables()
def _retry_after_seconds(payload, header):
    parameters = payload.get("parameters")
    delay = parameters.get("retry_after") if isinstance(parameters, dict) else None
    if type(delay) is not int or delay < 0:
        delay = None
    if not header:
        return delay
    try:
        header = header.strip()
        if header.isascii() and header.isdecimal():
            seconds = int(header)
        else:
            retry_at = parsedate_to_datetime(header)
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=UTC)
            seconds = ceil((retry_at - datetime.now(UTC)).total_seconds())
    except (ValueError, OverflowError):
        return delay
    return max(delay or 0, seconds)


@sensitive_variables()
def _receipt_id(receipt, chat_id):
    if not isinstance(receipt, dict):
        return None
    message_id = receipt.get("message_id")
    if type(message_id) is not int or not 0 < message_id < 2**63:
        return None
    if "chat" in receipt:
        chat = receipt["chat"]
        if (not isinstance(chat, dict) or chat.get("type") != "private"
                or type(chat.get("id")) is not int or chat["id"] != chat_id):
            return None
    return message_id


@sensitive_variables()
def _classify(response, chat_id):
    status = response.status_code
    if 500 <= status < 600:
        return TelegramResult(DeliveryResult.UNCERTAIN, DeliveryError.SERVER_ERROR)
    invalid = TelegramResult(DeliveryResult.UNCERTAIN, DeliveryError.INVALID_RESPONSE)
    if status != 200 and not 400 <= status < 500:
        return invalid
    try:
        payload = response.json()
    except (ValueError, RecursionError):
        payload = None
    if not isinstance(payload, dict):
        payload = {}

    # Conflicting evidence must never unlock a retry or create a receipt.
    ok = payload.get("ok")
    if ok is True or payload.get("result") is not None:
        if status == 200 and ok is True and "error_code" not in payload:
            message_id = _receipt_id(payload.get("result"), chat_id)
            if message_id is not None:
                return TelegramResult(DeliveryResult.ACCEPTED, message_id=message_id)
        return invalid
    if status in (401, 403):
        return TelegramResult(DeliveryResult.REJECTED, DeliveryError.REJECTED)
    if ok is False or (status == 429 and "ok" not in payload):
        code = payload.get("error_code")
        if status == 429 or (type(code) is int and code == 429):
            return TelegramResult(
                DeliveryResult.REJECTED, DeliveryError.RATE_LIMITED,
                retry_after_seconds=_retry_after_seconds(payload, response.headers.get("Retry-After")),
            )
        return TelegramResult(DeliveryResult.REJECTED, DeliveryError.REJECTED)

    return invalid


@sensitive_variables()
def send_message(*, config: SenderConfig, message: NotificationMessage, client: httpx.Client) -> TelegramResult:
    """Submit once with a dedicated caller-owned client and no default live transport.

    The sender must revalidate the event recipient with load_sender_config
    before the attempt and supply a client without hooks or transport retries.
    Only the rendered event can supply the message text.
    """
    if (type(config) is not SenderConfig or type(message) is not NotificationMessage
            or not isinstance(client, httpx.Client) or type(config.token) is not str
            or not re.fullmatch(r"[1-9][0-9]*:[A-Za-z0-9_-]+", config.token)):
        raise ValueError("Valid Telegram configuration, message and client are required.")
    _validate_chat_id(config.chat_id)

    # Build independently of client defaults (query parameters, cookies, auth).
    try:
        request = httpx.Request(
            "POST", f"https://api.telegram.org/bot{config.token}/sendMessage",
            json={"chat_id": config.chat_id, **message.send_parameters()},
            extensions={"timeout": _TIMEOUT.as_dict()},
        )
    except (httpx.InvalidURL, ValueError):
        raise ValueError("Invalid Telegram request.") from None

    _protect_http_logs()
    with _sending.set(True):
        try:
            response = client.send(request, auth=None, follow_redirects=False)
        except (httpx.ConnectTimeout, httpx.PoolTimeout):
            return TelegramResult(DeliveryResult.NOT_SENT, DeliveryError.TIMEOUT_BEFORE_SEND)
        except httpx.ConnectError:
            return TelegramResult(DeliveryResult.NOT_SENT, DeliveryError.CONNECTION_FAILED)
        except httpx.TimeoutException:
            return TelegramResult(DeliveryResult.UNCERTAIN, DeliveryError.TIMEOUT)
        except Exception:
            # Even a non-HTTPX transport exception can carry the full URL or body.
            return TelegramResult(DeliveryResult.UNCERTAIN, DeliveryError.TRANSPORT_ERROR)
        return _classify(response, config.chat_id)
