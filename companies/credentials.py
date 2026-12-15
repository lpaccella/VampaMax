from base64 import urlsafe_b64decode, urlsafe_b64encode
from pathlib import Path

from cryptography.fernet import Fernet
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.views.decorators.debug import sensitive_variables


KEY_ERROR = (
    "CREDENTIALS_MASTER_KEY_FILE must point to a readable file containing a valid Fernet key."
)


@sensitive_variables()
def _cipher():
    location = settings.CREDENTIALS_MASTER_KEY_FILE
    if not location:
        raise ImproperlyConfigured(KEY_ERROR)
    try:
        key = Path(location).read_bytes().rstrip(b"\n")
        if urlsafe_b64encode(urlsafe_b64decode(key)) != key:
            raise ValueError
        return Fernet(key)
    except (OSError, ValueError):
        raise ImproperlyConfigured(KEY_ERROR) from None


@sensitive_variables()
def encrypt_credential(token):
    return _cipher().encrypt(token.encode("utf-8"))


@sensitive_variables()
def decrypt_credential(ciphertext):
    return _cipher().decrypt(bytes(ciphertext)).decode("utf-8")
