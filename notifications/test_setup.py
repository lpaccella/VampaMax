import os
import subprocess
import sys

from django.apps import apps
from django.test import SimpleTestCase

from notifications.apps import NotificationsConfig


class NotificationsSetupTests(SimpleTestCase):
    def test_notifications_config_is_registered_once(self):
        configs = [config for config in apps.get_app_configs() if config.name == "notifications"]
        self.assertEqual(configs, [apps.get_app_config("notifications")])
        self.assertIsInstance(configs[0], NotificationsConfig)

    def test_telegram_defaults_to_off_without_secrets_or_network(self):
        # The test runner has already populated the registry. Guard a fresh startup.
        code = """
from unittest.mock import patch

with (
    patch("socket.getaddrinfo", side_effect=AssertionError("Unexpected DNS lookup")) as lookup,
    patch("socket.socket.connect", side_effect=AssertionError("Unexpected connection")) as connect,
):
    import django
    from django.conf import settings

    django.setup()
    lookup.assert_not_called()
    connect.assert_not_called()
    print(settings.TELEGRAM_REAL_ENABLED is False)
"""
        completed = subprocess.run(
            [sys.executable, "-c", code],
            env={
                "DJANGO_SETTINGS_MODULE": "vampamax.settings",
                "DJANGO_SECRET_KEY_FILE": os.environ["DJANGO_SECRET_KEY_FILE"],
                "POSTGRES_PASSWORD_FILE": os.environ["POSTGRES_PASSWORD_FILE"],
            },
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout.strip(), "True")
