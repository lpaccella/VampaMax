from pathlib import Path
from tempfile import TemporaryDirectory

from cryptography.fernet import Fernet, InvalidToken
from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured
from django.test import Client, TestCase
from django.urls import reverse

from .credentials import KEY_ERROR, decrypt_credential
from .models import Company, CompanySourceCredential


BRUMA_TOKEN = "fictional-bruma-api-token"
ORLA_TOKEN = "fictional-orla-api-token"
REPLACEMENT_TOKEN = "fictional-replacement-token"


class CompanyCredentialTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_user(username="test-owner")
        cls.bruma = Company.objects.create(name="Bruma Nácar")
        cls.orla = Company.objects.create(name="Orla Junco")
        cls.bruma_source = cls.bruma.sources.create(source="github", enabled=True)
        cls.orla_source = cls.orla.sources.create(source="github", enabled=False)

    def setUp(self):
        self.client.force_login(self.owner)
        self.bruma_url = reverse("companies:sources", args=[self.bruma.pk])
        self.orla_url = reverse("companies:sources", args=[self.orla.pk])
        self.key_directory = Path(self.enterContext(TemporaryDirectory()))
        self.master_key = Fernet.generate_key()
        self.key_file = self.key_directory / "credentials_master_key"
        self.key_file.write_bytes(self.master_key + b"\n")
        self.enterContext(self.settings(CREDENTIALS_MASTER_KEY_FILE=str(self.key_file)))

    def credential_data(self, source, token):
        return {"action": "save_credential", "company_source": source.pk, "token": token}

    def save_credential(self, url, source, token):
        self.assertRedirects(self.client.post(url, self.credential_data(source, token)), url)
        return CompanySourceCredential.objects.get(company_source=source)

    def test_saves_ciphertext_and_leaves_the_password_field_empty_on_reopen(self):
        with self.assertNoLogs("django"):
            credential = self.save_credential(self.bruma_url, self.bruma_source, BRUMA_TOKEN)
            reopened = self.client.get(self.bruma_url)

        ciphertext = bytes(credential.ciphertext)
        self.assertNotIn(BRUMA_TOKEN.encode(), ciphertext)
        self.assertEqual(Fernet(self.master_key).decrypt(ciphertext), BRUMA_TOKEN.encode())
        self.assertEqual(decrypt_credential(ciphertext), BRUMA_TOKEN)
        self.assertContains(reopened, "<dd>Configured</dd>", html=True)
        self.assertContains(reopened, 'type="password"')
        self.assertIsNone(reopened.context["credential_form"]["token"].value())
        self.assertNotContains(reopened, BRUMA_TOKEN)
        self.assertNotContains(reopened, ciphertext.decode("ascii"))

    def test_another_valid_fernet_key_fails_to_decrypt(self):
        credential = self.save_credential(self.bruma_url, self.bruma_source, BRUMA_TOKEN)
        other_key_file = self.key_directory / "other_key"
        other_key_file.write_bytes(Fernet.generate_key())

        with self.settings(CREDENTIALS_MASTER_KEY_FILE=str(other_key_file)):
            with self.assertRaises(InvalidToken):
                decrypt_credential(credential.ciphertext)

    def test_empty_token_keeps_the_saved_ciphertext_and_does_not_create_a_record(self):
        original = self.save_credential(self.bruma_url, self.bruma_source, BRUMA_TOKEN)

        with self.settings(CREDENTIALS_MASTER_KEY_FILE=None):
            kept = self.save_credential(self.bruma_url, self.bruma_source, "")
            response = self.client.post(self.orla_url, self.credential_data(self.orla_source, ""))

        self.assertEqual(kept.pk, original.pk)
        self.assertEqual(kept.ciphertext, original.ciphertext)
        self.assertRedirects(response, self.orla_url)
        self.assertEqual(CompanySourceCredential.objects.count(), 1)

    def test_replacement_does_not_change_the_other_company_or_source(self):
        original = self.save_credential(self.bruma_url, self.bruma_source, BRUMA_TOKEN)
        other = self.save_credential(self.orla_url, self.orla_source, ORLA_TOKEN)
        other_ciphertext = other.ciphertext
        bruma_gitlab = self.bruma.sources.create(source="gitlab", enabled=True)
        third = self.save_credential(self.bruma_url, bruma_gitlab, "fictional-gitlab-token")
        third_ciphertext = third.ciphertext

        replaced = self.save_credential(self.bruma_url, self.bruma_source, REPLACEMENT_TOKEN)

        self.assertEqual(replaced.pk, original.pk)
        self.assertNotEqual(replaced.ciphertext, original.ciphertext)
        self.assertEqual(decrypt_credential(replaced.ciphertext), REPLACEMENT_TOKEN)
        other.refresh_from_db()
        third.refresh_from_db()
        self.orla_source.refresh_from_db()
        self.assertEqual(other.ciphertext, other_ciphertext)
        self.assertEqual(third.ciphertext, third_ciphertext)
        self.assertFalse(self.orla_source.enabled)

    def test_other_company_source_is_rejected_without_echoing_the_token(self):
        original = self.save_credential(self.orla_url, self.orla_source, ORLA_TOKEN)
        self.assertContains(self.client.get(self.bruma_url), "<dd>Not configured</dd>", html=True)

        with self.assertNoLogs("django"):
            response = self.client.post(
                self.bruma_url, self.credential_data(self.orla_source, REPLACEMENT_TOKEN)
            )

        self.assertContains(response, "Select a configured source and enter a valid token.")
        self.assertNotContains(response, REPLACEMENT_TOKEN)
        self.assertNotContains(response, ORLA_TOKEN)
        self.assertFalse(response.context["credential_form"].is_bound)
        original.refresh_from_db()
        self.assertEqual(decrypt_credential(original.ciphertext), ORLA_TOKEN)
        self.assertEqual(CompanySourceCredential.objects.count(), 1)

    def test_missing_and_invalid_key_fail_without_leaking_or_overwriting(self):
        original = self.save_credential(self.bruma_url, self.bruma_source, BRUMA_TOKEN)
        malformed = self.key_directory / "malformed"
        malformed.write_bytes(self.master_key + b"!\n")
        for location in (None, str(self.key_directory / "missing"), str(malformed)):
            with self.subTest(location=location), self.settings(CREDENTIALS_MASTER_KEY_FILE=location):
                with self.assertRaisesMessage(ImproperlyConfigured, KEY_ERROR):
                    decrypt_credential(original.ciphertext)
                with self.assertLogs("django.request", level="ERROR") as logs:
                    response = self.client.post(
                        self.bruma_url, self.credential_data(self.bruma_source, REPLACEMENT_TOKEN)
                    )
                self.assertContains(response, "Credential encryption is unavailable.", status_code=503)
                self.assertNotContains(response, REPLACEMENT_TOKEN, status_code=503)
                self.assertNotContains(response, BRUMA_TOKEN, status_code=503)
                self.assertNotIn(REPLACEMENT_TOKEN, "\n".join(logs.output))
                self.assertNotIn(BRUMA_TOKEN, "\n".join(logs.output))
                stored = CompanySourceCredential.objects.get(pk=original.pk)
                self.assertEqual(stored.ciphertext, original.ciphertext)

    def test_credential_save_requires_authentication_and_csrf(self):
        data = self.credential_data(self.bruma_source, BRUMA_TOKEN)
        anonymous = Client()
        self.assertRedirects(
            anonymous.post(self.bruma_url, data), f"{reverse('login')}?next={self.bruma_url}"
        )
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.owner)

        response = csrf_client.post(self.bruma_url, data)

        self.assertNotContains(response, BRUMA_TOKEN, status_code=403)
        self.assertFalse(CompanySourceCredential.objects.exists())
