import os
import runpy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase


class SecretSettingsTests(SimpleTestCase):
    def setUp(self):
        secret_directory = Path(self.enterContext(TemporaryDirectory()))
        django_key = secret_directory / "django_secret_key"
        postgres_password = secret_directory / "postgres_password"
        django_key.write_text("fixture-django-key\n", encoding="utf-8")
        postgres_password.write_text(" fixture-db-password \n\n", encoding="utf-8")
        self.secret_paths = {
            "DJANGO_SECRET_KEY_FILE": django_key,
            "POSTGRES_PASSWORD_FILE": postgres_password,
        }
        self.environment = {
            variable: str(path) for variable, path in self.secret_paths.items()
        }

    def read_settings(self, environment):
        with patch.dict(os.environ, environment, clear=True):
            return runpy.run_path(str(Path(__file__).with_name("settings.py")))

    def test_reads_secrets_from_files(self):
        settings = self.read_settings(self.environment)

        self.assertEqual(settings["SECRET_KEY"], "fixture-django-key")
        self.assertEqual(
            settings["DATABASES"]["default"],
            {
                "ENGINE": "django.db.backends.postgresql",
                "NAME": "vampamax",
                "USER": "vampamax",
                "PASSWORD": " fixture-db-password ",
                "HOST": "db",
            },
        )

    def test_requires_each_secret_path(self):
        for variable in self.secret_paths:
            with self.subTest(variable=variable):
                environment = self.environment.copy()
                del environment[variable]
                with self.assertRaisesMessage(
                    ImproperlyConfigured, f"{variable} must point to a secret file."
                ):
                    self.read_settings(environment)

    def test_requires_each_secret_file(self):
        for variable, path in self.secret_paths.items():
            with self.subTest(variable=variable):
                environment = self.environment | {variable: str(path.with_suffix(".missing"))}
                with self.assertRaisesMessage(
                    ImproperlyConfigured,
                    f"{variable} must point to a readable UTF-8 secret file.",
                ):
                    self.read_settings(environment)

    def test_requires_each_secret_file_to_be_nonempty(self):
        for variable, path in self.secret_paths.items():
            with self.subTest(variable=variable):
                blank_secret = path.with_suffix(".blank")
                blank_secret.write_text(" \n", encoding="utf-8")
                environment = self.environment | {variable: str(blank_secret)}
                with self.assertRaisesMessage(
                    ImproperlyConfigured, f"{variable} points to an empty secret file."
                ):
                    self.read_settings(environment)
