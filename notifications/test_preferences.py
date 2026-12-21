from datetime import UTC, time

from django.conf import settings
from django.core import serializers
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.forms import model_to_dict
from django.test import TestCase

from companies.credentials import decrypt_credential, encrypt_credential
from companies.models import Company

from .models import NotificationPreferences


OWNER_CHAT = 761298341
OTHER_CHAT = 873214965


class NotificationPreferencesTests(TestCase):
    def configured(self, *, enabled=False):
        preferences = NotificationPreferences()
        preferences.set_recipient(OWNER_CHAT)
        preferences.confirm_owner_chat(chat_id=OWNER_CHAT, chat_type="private")
        preferences.enabled = enabled
        preferences.save()
        return preferences

    def test_empty_installation_needs_no_recipient_or_key(self):
        with self.settings(CREDENTIALS_MASTER_KEY_FILE=None):
            self.assertFalse(NotificationPreferences.objects.exists())
            draft = NotificationPreferences.objects.create()
            self.assertFalse(draft.enabled)
            self.assertFalse(draft.is_complete)
            self.assertFalse(draft.is_active)
            self.assertEqual(draft.masked_recipient, "Not configured")
            self.assertEqual((draft.summary_time, draft.time_zone), (time(18), "Europe/Paris"))
            self.assertIsNone(draft.recipient_ciphertext)
            self.assertIsNone(draft.confirmed_recipient)

    def test_one_configuration_for_all_companies_even_when_disabled(self):
        Company.objects.create(name="Bruma Nácar")
        Company.objects.create(name="Orla Junco")
        self.configured()
        with self.assertRaises(ValidationError):
            NotificationPreferences.objects.create()
        for scope in ("installation", "company"):
            with self.subTest(scope=scope), self.assertRaises(IntegrityError), transaction.atomic():
                NotificationPreferences.objects.bulk_create([NotificationPreferences(scope=scope)])
        self.assertEqual(NotificationPreferences.objects.get().scope, "installation")

    def test_read_back_custom_local_schedule_and_approved_policies_without_transport(self):
        preferences = self.configured()
        self.assertTrue(preferences.is_complete)
        self.assertFalse(preferences.is_active)
        preferences.summary_time = time(7, 45)
        preferences.time_zone = "America/Argentina/Buenos_Aires"
        preferences.enabled = True
        preferences.save()
        stored = NotificationPreferences.objects.get()
        self.assertTrue(stored.is_active)
        self.assertEqual((stored.summary_time, stored.time_zone), (time(7, 45), preferences.time_zone))
        self.assertEqual(stored.alert_policy, "high_or_critical")
        self.assertEqual(stored.initial_batch_policy, "summary_only")
        self.assertEqual(stored.permission_policy, "inbox_only")
        self.assertEqual(stored.error_policy, "inbox_only")
        self.assertEqual(stored.budget_policy, "once_per_episode")
        self.assertFalse(settings.TELEGRAM_REAL_ENABLED)

    def test_invalid_or_offset_times_and_unknown_iana_names_are_rejected(self):
        preferences = self.configured(enabled=True)
        for field, values in (
            ("summary_time", [None, "24:00", "12:60", "09:00+01:00", time(9, tzinfo=UTC)]),
            ("time_zone", ["", " ", "localtime", "Mars/Olympus", "+02:00"]),
        ):
            for value in values:
                with self.subTest(field=field, value=value):
                    preferences.refresh_from_db()
                    setattr(preferences, field, value)
                    self.assertFalse(preferences.is_active)
                    with self.assertRaises(ValidationError) as error:
                        preferences.save()
                    self.assertIn(field, error.exception.message_dict)
        self.assertTrue(NotificationPreferences.objects.get().is_active)

    def test_midnight_is_a_valid_local_time(self):
        preferences = self.configured(enabled=True)
        preferences.summary_time = "00:00"
        preferences.save()
        preferences.refresh_from_db()
        self.assertEqual(preferences.summary_time, time.min)
        self.assertTrue(preferences.is_active)

    def test_activation_requires_a_matching_confirmed_private_chat(self):
        draft = NotificationPreferences(enabled=True)
        with self.assertRaises(ValidationError):
            draft.save()
        for invalid in (None, True, 0, -OWNER_CHAT, "@channel", "fictional:bot-token"):
            with self.assertRaises(ValidationError) as error:
                draft.set_recipient(invalid)
            self.assertNotIn(str(invalid), str(error.exception))
        draft.set_recipient(OWNER_CHAT)
        draft.save()
        for chat_id, kind in ((OTHER_CHAT, "private"), (OWNER_CHAT, "group"), (OWNER_CHAT, "channel")):
            with self.assertRaises(ValidationError) as error:
                draft.confirm_owner_chat(chat_id=chat_id, chat_type=kind)
            self.assertNotIn(str(chat_id), str(error.exception))
        draft.enabled = True
        with self.assertRaises(ValidationError):
            draft.save()
        self.assertFalse(NotificationPreferences.objects.get().enabled)

    def test_recipient_change_invalidates_the_previous_confirmation(self):
        preferences = self.configured(enabled=True)
        original = preferences.confirmed_recipient
        preferences.set_recipient(OWNER_CHAT)
        self.assertEqual(preferences.confirmed_recipient, original)
        preferences.set_recipient(OTHER_CHAT)
        preferences.save()
        preferences.refresh_from_db()
        self.assertFalse(preferences.enabled)
        self.assertFalse(preferences.is_complete)
        self.assertIsNone(preferences.confirmed_recipient)
        with self.assertRaises(ValidationError):
            preferences.confirm_owner_chat(chat_id=OWNER_CHAT, chat_type="private")
        preferences.confirm_owner_chat(chat_id=OTHER_CHAT, chat_type="private")
        self.assertNotEqual(preferences.confirmed_recipient, original)
        self.assertFalse(preferences.is_active)
        preferences.enabled = True
        preferences.save()
        self.assertTrue(NotificationPreferences.objects.get().is_active)

    def test_unset_policies_are_only_allowed_in_drafts(self):
        preferences = self.configured()
        for field in ("alert_policy", "initial_batch_policy", "permission_policy", "error_policy", "budget_policy"):
            with self.subTest(field=field):
                approved = getattr(preferences, field)
                setattr(preferences, field, "")
                preferences.save()
                self.assertFalse(preferences.is_complete)
                preferences.enabled = True
                with self.assertRaises(ValidationError):
                    preferences.save()
                preferences.enabled = False
                setattr(preferences, field, "unknown")
                with self.assertRaises(ValidationError):
                    preferences.save()
                setattr(preferences, field, approved)

    def test_protected_recipient_and_safe_representations(self):
        with self.assertNoLogs("django"):
            self.configured(enabled=True)
            stored = NotificationPreferences.objects.get()
            self.assertTrue(stored.is_active)
        ciphertext = bytes(stored.recipient_ciphertext)
        self.assertNotIn(str(OWNER_CHAT).encode(), ciphertext)
        self.assertEqual(decrypt_credential(ciphertext), str(OWNER_CHAT))
        self.assertFalse(any("token" in field.name for field in stored._meta.fields))
        self.assertEqual(stored.masked_recipient, "Private chat ••••")
        for rendered in (
            str(stored), repr(stored), repr(NotificationPreferences.objects.all()),
            stored.masked_recipient, repr(model_to_dict(stored)), serializers.serialize("json", [stored]),
        ):
            self.assertNotIn(str(OWNER_CHAT), rendered)
            self.assertNotIn(ciphertext.decode("ascii"), rendered)

    def test_unreadable_or_malformed_destination_fails_closed(self):
        preferences = self.configured(enabled=True)
        with self.settings(CREDENTIALS_MASTER_KEY_FILE=None):
            self.assertFalse(preferences.is_active)
            with self.assertRaises(ValidationError):
                preferences.save()
        for value in (b"damaged", encrypt_credential("-123"), encrypt_credential("fictional:bot-token")):
            preferences.recipient_ciphertext = value
            self.assertFalse(preferences.is_active)
            with self.assertRaises(ValidationError) as error:
                preferences.save()
            self.assertNotIn("fictional:bot-token", str(error.exception))
            self.assertNotIn(str(OWNER_CHAT), str(error.exception))

    def test_database_rejects_incomplete_activation_even_when_bypassing_save(self):
        draft = NotificationPreferences.objects.create()
        for configured in (False, True):
            if configured:
                draft.set_recipient(OWNER_CHAT)
                draft.save()
            with self.assertRaises(IntegrityError), transaction.atomic():
                NotificationPreferences.objects.update(enabled=True)

    def test_database_enforces_schedule_policies_and_exact_confirmation(self):
        self.configured(enabled=True)
        for changes in (
            {"time_zone": ""}, {"time_zone": "Mars/Olympus"}, {"summary_time": None},
            {"alert_policy": ""}, {"initial_batch_policy": "individual"},
            {"permission_policy": "broadcast"}, {"error_policy": ""}, {"budget_policy": ""},
            {"recipient_ciphertext": None}, {"recipient_ciphertext": b""},
            {"recipient_ciphertext": encrypt_credential(str(OTHER_CHAT))},
            {"confirmed_recipient": None}, {"confirmed_recipient": b"unrelated"},
        ):
            with self.subTest(fields=list(changes)), self.assertRaises(IntegrityError), transaction.atomic():
                NotificationPreferences.objects.update(**changes)
        # PostgreSQL itself accepts 24:00. It is not a Python local time.
        with self.assertRaises(IntegrityError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("UPDATE notifications_notificationpreferences SET summary_time = TIME '24:00'")
        self.assertTrue(NotificationPreferences.objects.get().is_active)
