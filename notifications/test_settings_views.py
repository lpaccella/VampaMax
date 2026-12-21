import re
from datetime import time
from secrets import token_urlsafe
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from procrastinate.contrib.django.models import ProcrastinateJob

from .models import DeliveryAttempt, NotificationEvent, NotificationPreferences


CHAT = 761298341
HOST = "inbox.private.example"
ORIGIN = f"https://{HOST}"


@override_settings(
    TELEGRAM_REAL_ENABLED=False, TELEGRAM_SENDER=False, TELEGRAM_TOKEN_FILE=None,
    TELEGRAM_PRIVATE_ORIGIN=ORIGIN, TELEGRAM_ALLOWED_HOST=HOST,
)
class NotificationSettingsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_user(username="fictional-owner")
        cls.url = reverse("notifications:settings")

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        self.token = "123:fictional_" + token_urlsafe(16)
        self.read_token = self.enterContext(patch("notifications.config._read_token", return_value=self.token))
        self.send = self.enterContext(patch("httpx.Client.send"))
        self.connect = self.enterContext(patch(
            "socket.socket.connect", side_effect=AssertionError("Unexpected network"),
        ))
        self.queue_count = ProcrastinateJob.objects.count()

    def tearDown(self):
        self.read_token.assert_not_called()
        self.send.assert_not_called()
        self.connect.assert_not_called()
        self.assertFalse(NotificationEvent.objects.exists())
        self.assertFalse(DeliveryAttempt.objects.exists())
        self.assertEqual(ProcrastinateJob.objects.count(), self.queue_count)

    def configure(self, *, confirmed=True, enabled=False):
        preferences = NotificationPreferences()
        preferences.set_recipient(CHAT)
        if confirmed:
            preferences.confirm_owner_chat(chat_id=CHAT, chat_type="private")
        preferences.enabled = enabled
        preferences.save()
        return preferences

    def submission(self, **changes):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        # Use the settings form's own CSRF token, never the sign-out token.
        opening = f'<form method="post" action="{self.url}">'
        form = response.content.decode().partition(opening)[2].partition("</form>")[0]
        token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', form)
        self.assertIsNotNone(token)
        return {
            "csrfmiddlewaretoken": token[1], "summary_time": "07:45", "time_zone": "America/Argentina/Buenos_Aires",
            "alert_policy": "high_or_critical", "initial_batch_policy": "summary_only",
            "permission_policy": "inbox_only", "error_policy": "inbox_only", "budget_policy": "once_per_episode",
            **changes,
        }

    def assert_private(self, response, preferences):
        html = response.content.decode()
        for value in (str(CHAT), self.token, HOST, bytes(preferences.recipient_ciphertext).decode(),
                      bytes(preferences.confirmed_recipient).hex()):
            self.assertFalse(value in html, "The page exposed protected configuration.")
        self.assertIn("no-store", response.headers["Cache-Control"])

    def test_anonymous_and_expired_sessions_require_login(self):
        self.configure()
        anonymous = Client()
        login = f"{reverse('login')}?next={self.url}"
        response = anonymous.get(self.url)
        self.assertRedirects(response, login, fetch_redirect_response=False)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertNotContains(anonymous.get(login), ">Notifications</a>")
        data = self.submission(enabled="on")
        self.client.session.delete()
        self.assertRedirects(self.client.post(self.url, data), login, fetch_redirect_response=False)
        self.assertFalse(NotificationPreferences.objects.get().enabled)

    def test_multiple_accounts_do_not_identify_a_unique_owner(self):
        data = self.submission()
        get_user_model().objects.create_user(username="other-account")
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(self.url, data).status_code, 403)
        self.assertFalse(NotificationPreferences.objects.exists())

    def test_navigation_and_empty_installation_are_private_and_read_only(self):
        self.assertContains(self.client.get(reverse("home")), f'href="{self.url}"')
        response = self.client.get(self.url, {"enabled": "on"})
        self.assertTemplateUsed(response, "notifications/settings.html")
        self.assertContains(response, f'href="{self.url}" aria-current="page"')
        self.assertIn("no-store", response.headers["Cache-Control"])
        for expected in ("Incomplete", "Not configured", "Disabled in this process",
                         'value="18:00:00"', 'value="Europe/Paris" selected'):
            self.assertContains(response, expected)
        self.assertEqual(self.client.head(self.url).status_code, 200)
        self.assertFalse(NotificationPreferences.objects.exists())

    def test_csrf_and_method_checks_prevent_writes(self):
        self.configure()
        data = self.submission(enabled="on")
        del data["csrfmiddlewaretoken"]
        self.assertEqual(self.client.post(self.url, data).status_code, 403)
        data["csrfmiddlewaretoken"] = "x" * 64
        self.assertEqual(self.client.post(self.url, data).status_code, 403)
        for method in (self.client.put, self.client.patch, self.client.delete):
            response = method(self.url, HTTP_X_CSRFTOKEN=self.client.cookies["csrftoken"].value)
            self.assertEqual(response.status_code, 405)
        self.assertFalse(NotificationPreferences.objects.get().enabled)

    def test_first_save_allows_a_disabled_draft_but_activation_requires_confirmation(self):
        data = self.submission(summary_time="00:00", time_zone="UTC", enabled="on")
        response = self.client.post(self.url, data)
        self.assertContains(response, "confirm the private chat", status_code=400)
        self.assertFalse(NotificationPreferences.objects.exists())
        del data["enabled"]
        self.assertRedirects(self.client.post(self.url, data), self.url)
        draft = NotificationPreferences.objects.get()
        self.assertFalse(draft.enabled)
        self.assertEqual((draft.summary_time, draft.time_zone), (time.min, "UTC"))
        draft.set_recipient(CHAT)
        draft.save()
        self.assertEqual(self.client.post(self.url, self.submission(enabled="on")).status_code, 400)
        self.assertFalse(NotificationPreferences.objects.get().enabled)

    def test_confirmed_recipient_can_activate_and_disable_without_delivery(self):
        preferences = self.configure()
        response = self.client.get(self.url)
        self.assertContains(response, "Private chat ••••")
        self.assertContains(response, ">Disabled<")
        self.assert_private(response, preferences)
        data = self.submission(enabled="on")
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            saved = self.client.post(self.url, data)
        self.assertEqual(callbacks, [])
        self.assertRedirects(saved, self.url, fetch_redirect_response=False)
        self.assertIn("no-store", saved.headers["Cache-Control"])
        stored = NotificationPreferences.objects.get()
        self.assertTrue(stored.is_active)
        self.assertEqual((stored.summary_time, stored.time_zone), (time(7, 45), data["time_zone"]))
        self.assertEqual(stored.confirmed_recipient, preferences.confirmed_recipient)
        self.assertFalse(settings.TELEGRAM_REAL_ENABLED)
        response = self.client.get(self.url)
        self.assertContains(response, ">Active<")
        self.assertContains(response, "Disabled in this process")
        self.assert_private(response, stored)
        self.assertRedirects(self.client.post(self.url, self.submission()), self.url)
        self.assertFalse(NotificationPreferences.objects.get().enabled)

    def test_incomplete_policy_is_allowed_only_in_a_disabled_draft(self):
        self.configure()
        draft = self.submission(alert_policy="")
        self.assertRedirects(self.client.post(self.url, draft), self.url)
        self.assertEqual(NotificationPreferences.objects.get().alert_policy, "")
        self.assertEqual(self.client.post(self.url, {**draft, "enabled": "on"}).status_code, 400)
        self.assertFalse(NotificationPreferences.objects.get().enabled)
        self.assertRedirects(self.client.post(self.url, self.submission(enabled="on")), self.url)
        self.assertTrue(NotificationPreferences.objects.get().is_active)

    def test_unreadable_destination_blocks_updates_without_exposing_configuration(self):
        preferences = self.configure(enabled=True)
        original = NotificationPreferences.objects.values().get()
        with self.settings(CREDENTIALS_MASTER_KEY_FILE=None):
            self.assertContains(self.client.get(self.url), "Incomplete")
            response = self.client.post(self.url, self.submission(enabled="on"))
            self.assertContains(response, "The protected destination is unavailable.", status_code=400)
            self.assert_private(response, preferences)
        self.assertEqual(NotificationPreferences.objects.values().get(), original)

    def test_invalid_values_do_not_change_or_reflect_settings(self):
        preferences = self.configure(enabled=True)
        original = NotificationPreferences.objects.values().get()
        data = self.submission(enabled="on")
        for changes in (
            {"time_zone": "localtime"}, {"time_zone": "Mars/Olympus"}, {"time_zone": self.token},
            {"summary_time": "24:00"}, {"summary_time": "04:00+02:00"}, {"summary_time": self.token},
            {"alert_policy": self.token}, {"budget_policy": ""}, {"enabled": "unexpected"},
            {"time_zone": ["UTC", "Europe/Paris"]},
        ):
            with self.subTest(fields=list(changes)):
                response = self.client.post(self.url, {**data, **changes})
                self.assertContains(response, "Preferences not saved", status_code=400)
                self.assertContains(response, ">Active<", status_code=400)
                self.assert_private(response, preferences)
                self.assertEqual(NotificationPreferences.objects.values().get(), original)

    def test_transport_origin_and_recipient_cannot_be_submitted(self):
        preferences = self.configure()
        original = NotificationPreferences.objects.values().get()
        data = self.submission(enabled="on")
        for key in ("private_origin", "TELEGRAM_PRIVATE_ORIGIN", "TELEGRAM_ALLOWED_HOST", "TELEGRAM_REAL_ENABLED",
                    "TELEGRAM_SENDER", "token", "chat_id", "recipient_ciphertext", "confirmed_recipient", "scope"):
            with self.subTest(key=key):
                response = self.client.post(self.url, {**data, key: self.token})
                self.assertEqual(response.status_code, 400)
                self.assert_private(response, preferences)
                self.assertEqual(NotificationPreferences.objects.values().get(), original)
        self.assertFalse(settings.TELEGRAM_REAL_ENABLED)
        self.assertFalse(settings.TELEGRAM_SENDER)
        self.assertEqual((settings.TELEGRAM_PRIVATE_ORIGIN, settings.TELEGRAM_ALLOWED_HOST), (ORIGIN, HOST))

    def test_transport_status_never_loads_credentials_even_with_fictional_sender_flags(self):
        preferences = self.configure(enabled=True)
        with self.settings(TELEGRAM_REAL_ENABLED=True, TELEGRAM_TOKEN_FILE="/fictional/sender"):
            self.assertContains(self.client.get(self.url), "Disabled in this process")
            with self.settings(TELEGRAM_SENDER=True):
                with self.settings(TELEGRAM_PRIVATE_ORIGIN="http://localhost"):
                    self.assertContains(self.client.get(self.url), "Blocked by private link configuration")
                with self.settings(TELEGRAM_TOKEN_FILE=None):
                    self.assertContains(self.client.get(self.url), "Sender credentials not configured")
                response = self.client.post(self.url, self.submission(enabled="on"), follow=True)
                self.assertContains(response, "credentials and delivery unverified")
                self.assertNotContains(response, "/fictional/sender")
                self.assert_private(response, preferences)
