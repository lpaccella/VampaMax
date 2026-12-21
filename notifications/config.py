"""Resolve the installation's private link origin and worker-only Telegram settings.

Loading configuration never makes a request or grants permission for a live test.
The sender must supply the recipient fingerprint frozen on the event.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.core.validators import validate_domain_name
from django.views.decorators.debug import sensitive_variables

from .models import NotificationPreferences


@dataclass(frozen=True, slots=True)
class SenderConfig:
    """Short-lived transport inputs. Queue only the event identifier."""

    origin: str = field(repr=False)
    chat_id: int = field(repr=False)
    token: str = field(repr=False)


@sensitive_variables()
def private_origin():
    """Match the entire origin against an independently authorized DNS name."""
    host = settings.TELEGRAM_ALLOWED_HOST
    base = settings.TELEGRAM_PRIVATE_ORIGIN
    if (isinstance(host, str) and re.fullmatch(r"[a-zA-Z0-9.-]+", host)
            and isinstance(base, str) and base.isascii()):
        host = host.lower()
        try:
            validate_domain_name(host)
        except ValidationError:
            pass
        else:
            # Compare before any URL parsing can remove whitespace or empty
            # query/fragment delimiters. Only the HTTPS default port is implicit.
            origin = f"https://{host}"
            if (not host.endswith((".", ".localhost")) and host != "localhost"
                    and base.lower().removesuffix("/") in (origin, f"{origin}:443")):
                return origin
    raise ImproperlyConfigured("A private HTTPS origin matching the authorized host is required.")


def local_test_origin(base):
    """Explicit loopback fixture for local previews, never used by the sender."""
    match = isinstance(base, str) and re.fullmatch(
        r"(https?://(?:127\.0\.0\.1|localhost|\[::1\])(?::([1-9][0-9]{0,4}))?)/?", base,
    )
    if not match or (match[2] and int(match[2]) > 65535):
        raise ImproperlyConfigured("Local tests require a loopback origin.")
    return match[1]


@sensitive_variables()
def _read_token():
    location = settings.TELEGRAM_TOKEN_FILE
    try:
        path = Path(location)
        if path.is_absolute():
            path = path.resolve(strict=True)
            if not path.is_relative_to(settings.BASE_DIR) and path.is_file():
                token = path.read_bytes().rstrip(b"\n")
                if re.fullmatch(rb"[1-9][0-9]*:[A-Za-z0-9_-]+", token):
                    return token.decode("ascii")
    except (OSError, ValueError, TypeError):
        pass
    raise ImproperlyConfigured("A readable external Telegram token file is required.")


@sensitive_variables()
def load_sender_config(*, recipient):
    """Return None when disabled. Fail closed on missing or stale delivery inputs."""
    if not settings.TELEGRAM_REAL_ENABLED or not settings.TELEGRAM_SENDER:
        return None

    origin = private_origin()
    preferences = NotificationPreferences.objects.filter(scope="installation").first()
    if (preferences is None or not preferences.is_active
            or not isinstance(recipient, (bytes, memoryview))
            or recipient != preferences.confirmed_recipient):
        raise ImproperlyConfigured("The event requires the current confirmed private recipient.")
    chat_id = preferences._read_recipient()
    return SenderConfig(origin=origin, chat_id=chat_id, token=_read_token())
