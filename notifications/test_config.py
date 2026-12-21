import os
import secrets
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, TestCase, override_settings

from .config import load_sender_config, local_test_origin, private_origin
from .models import NotificationPreferences


HOST = "inbox.private.example"
ORIGIN = f"https://{HOST}"
CHAT = 761298341


@override_settings(TELEGRAM_ALLOWED_HOST=HOST, TELEGRAM_PRIVATE_ORIGIN=ORIGIN)
class PrivateOriginTests(SimpleTestCase):
    def test_exact_https_origin_normalizes_case_default_port_and_root(self):
        hosts = list(settings.ALLOWED_HOSTS)
        with patch("socket.getaddrinfo", side_effect=AssertionError("Unexpected DNS lookup")):
            for base in (ORIGIN, ORIGIN + "/", ORIGIN.upper() + ":443/"):
                with self.settings(TELEGRAM_PRIVATE_ORIGIN=base):
                    self.assertEqual(private_origin(), ORIGIN)
        self.assertEqual(settings.ALLOWED_HOSTS, hosts)
        self.assertNotIn(HOST, hosts)

    def test_authorization_is_independent_of_the_supplied_url(self):
        for host in ("", None, "*.private.example", ".private.example", "other.example", HOST + ":443"):
            with self.settings(TELEGRAM_ALLOWED_HOST=host), self.assertRaises(ImproperlyConfigured):
                private_origin()

    def test_rejects_manipulated_origins_without_echoing_input(self):
        for base in (
            "", None, HOST, f"//{HOST}", f"http://{HOST}", f"https://user:fictional@{HOST}",
            f"https://@{HOST}", ORIGIN + "@other.example", ORIGIN + ".other.example",
            ORIGIN + ".", ORIGIN + ":8443", ORIGIN + ":", ORIGIN + "/path",
            ORIGIN + "//", ORIGIN + "/;params", ORIGIN + "/?", ORIGIN + "?key=fictional",
            ORIGIN + "#", ORIGIN + "/#fictional", ORIGIN + "%2f", ORIGIN + "\\other.example",
            ORIGIN + "\n", " " + ORIGIN, "https://inbox.\tprivate.example", "https://[::1",
        ):
            with self.subTest(base=base), self.settings(TELEGRAM_PRIVATE_ORIGIN=base):
                with self.assertRaises(ImproperlyConfigured) as error:
                    private_origin()
                self.assertNotIn("fictional", str(error.exception))

    def test_even_matching_invalid_hosts_and_loopback_cannot_authorize_delivery(self):
        for host in (
            "localhost", "chat.localhost", "127.0.0.1", "127.1", "2130706433", "0x7f000001",
            "[::1]", "[::ffff:127.0.0.1]", "user@" + HOST, HOST + ".", HOST + "\n",
            HOST + "/path", HOST + "?", HOST + "#fragment", "inbox..example",
        ):
            with self.subTest(host=host), self.settings(
                TELEGRAM_ALLOWED_HOST=host, TELEGRAM_PRIVATE_ORIGIN=f"https://{host}",
            ), self.assertRaises(ImproperlyConfigured):
                private_origin()

    def test_loopback_requires_the_separate_local_test_helper(self):
        for base in ("http://127.0.0.1:8000", "http://localhost", "https://[::1]:443"):
            self.assertEqual(local_test_origin(base + "/"), base)
        for base in (
            ORIGIN, "http://localhost.other.example", "http://0.0.0.0", "http://localhost:0",
            "http://127.0.0.1:65536", "http://localhost/?", "http://user@localhost", None,
        ):
            with self.assertRaises(ImproperlyConfigured):
                local_test_origin(base)


class SenderIsolationTests(SimpleTestCase):
    def test_disabled_or_non_sender_never_reads_file_or_queries_preferences(self):
        for enabled, sender in ((False, False), (False, True), (True, False)):
            with self.settings(TELEGRAM_REAL_ENABLED=enabled, TELEGRAM_SENDER=sender,
                               TELEGRAM_TOKEN_FILE=None), patch("notifications.config._read_token") as read:
                self.assertIsNone(load_sender_config(recipient=None))
                read.assert_not_called()

    def test_startup_is_lazy_even_with_sender_environment(self):
        code = """
import os, sys
def guard(event, args):
    if event == "open" and args[0] == os.environ["TELEGRAM_TOKEN_FILE"]:
        raise AssertionError("Unexpected token read at startup")
    if event in ("socket.connect", "socket.getaddrinfo"):
        raise AssertionError("Unexpected network access")
sys.addaudithook(guard)
import django
django.setup()
from django.conf import settings
from notifications.config import load_sender_config
assert settings.TELEGRAM_REAL_ENABLED
assert settings.TELEGRAM_SENDER == (os.environ["VAMPAMAX_TELEGRAM_SENDER"] == "1")
if settings.TELEGRAM_SENDER:
    assert settings.TELEGRAM_TOKEN_FILE == os.environ["TELEGRAM_TOKEN_FILE"]
else:
    assert settings.TELEGRAM_TOKEN_FILE is None
    assert load_sender_config(recipient=None) is None
"""
        for role in ("0", "1"):
            result = subprocess.run(
                [sys.executable, "-c", code], capture_output=True, timeout=20,
                env={
                    "DJANGO_SETTINGS_MODULE": "vampamax.settings",
                    "DJANGO_SECRET_KEY_FILE": os.environ["DJANGO_SECRET_KEY_FILE"],
                    "POSTGRES_PASSWORD_FILE": os.environ["POSTGRES_PASSWORD_FILE"],
                    "VAMPAMAX_TELEGRAM_REAL_ENABLED": "1",
                    "VAMPAMAX_TELEGRAM_SENDER": role,
                    "TELEGRAM_TOKEN_FILE": "/run/secrets/fictional_missing_token",
                },
            )
            self.assertEqual(result.returncode, 0, "Startup isolation check failed.")


@override_settings(
    TELEGRAM_REAL_ENABLED=True, TELEGRAM_SENDER=True,
    TELEGRAM_PRIVATE_ORIGIN=ORIGIN, TELEGRAM_ALLOWED_HOST=HOST,
)
class SenderConfigTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "fictional-token"
        self.token = "123:fictional_" + secrets.token_urlsafe(16)
        self.enterContext(self.settings(TELEGRAM_TOKEN_FILE=str(self.path)))

    def activate(self, preferences, chat=CHAT):
        preferences.set_recipient(chat)
        preferences.confirm_owner_chat(chat_id=chat, chat_type="private")
        preferences.enabled = True
        preferences.save()
        return bytes(preferences.confirmed_recipient)

    def test_no_recipient_or_disabled_draft_stops_before_token_read(self):
        with patch("notifications.config._read_token") as read:
            with self.assertRaises(ImproperlyConfigured):
                load_sender_config(recipient=None)
            preferences = NotificationPreferences.objects.create()
            with self.assertRaises(ImproperlyConfigured):
                load_sender_config(recipient=b"x" * 32)
            recipient = self.activate(preferences)
            preferences.enabled = False
            preferences.save()
            with self.assertRaises(ImproperlyConfigured):
                load_sender_config(recipient=recipient)
            read.assert_not_called()

    def test_changed_chat_cannot_redirect_a_saved_event_even_after_reconfirmation(self):
        preferences = NotificationPreferences()
        previous = self.activate(preferences)
        self.activate(preferences, chat=873214965)
        with patch("notifications.config._read_token") as read:
            for invalid in (previous, None, b"", CHAT, preferences.recipient_ciphertext):
                with self.assertRaises(ImproperlyConfigured):
                    load_sender_config(recipient=invalid)
            read.assert_not_called()

    def test_invalid_origin_or_unreadable_destination_never_opens_token(self):
        recipient = self.activate(NotificationPreferences())
        with patch("notifications.config._read_token") as read:
            for changes in (dict(TELEGRAM_PRIVATE_ORIGIN="http://localhost:8000"),
                            dict(CREDENTIALS_MASTER_KEY_FILE=None)):
                with self.settings(**changes), self.assertRaises(ImproperlyConfigured):
                    load_sender_config(recipient=recipient)
            read.assert_not_called()

    def test_requires_an_external_regular_file_and_rejects_empty_or_unsafe_tokens(self):
        recipient = self.activate(NotificationPreferences())
        for location in (None, "", "relative-token", self.path, self.path.parent, settings.BASE_DIR / "manage.py"):
            with self.settings(TELEGRAM_TOKEN_FILE=location), self.assertRaises(ImproperlyConfigured):
                load_sender_config(recipient=recipient)
        for value in (b"", b" \n", b"\xff", b"no-colon", b"123:", b"123:invalid/path",
                      b"123:invalid?query", self.token.encode() + b"\nextra"):
            self.path.write_bytes(value)
            with self.assertNoLogs("django"), self.assertRaises(ImproperlyConfigured) as error:
                load_sender_config(recipient=recipient)
            self.assertNotIn(self.token, repr(error.exception))
            self.assertNotIn(str(self.path), str(error.exception))
            self.assertIsNone(error.exception.__context__)

    def test_fictional_settings_are_private_and_not_cached(self):
        recipient = self.activate(NotificationPreferences())
        self.path.write_text(self.token + "\n", encoding="ascii")
        with self.assertNoLogs("django"), patch("socket.socket.connect") as connect:
            config = load_sender_config(recipient=recipient)
            connect.assert_not_called()
        self.assertEqual(config.origin, ORIGIN)
        self.assertTrue(config.chat_id == CHAT and config.token == self.token)
        for value in (self.token, str(CHAT), HOST, str(self.path)):
            self.assertNotIn(value, repr(config))
            self.assertNotIn(value, str(config))
        self.path.write_bytes(b"")
        with self.assertRaises(ImproperlyConfigured):
            load_sender_config(recipient=recipient)
