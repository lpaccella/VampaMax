from django.apps import apps
from django.test import SimpleTestCase

from inbox.apps import InboxConfig


class InboxSetupTests(SimpleTestCase):
    def test_inbox_config_is_registered_once(self):
        configs = [config for config in apps.get_app_configs() if config.name == "inbox"]
        self.assertEqual(configs, [apps.get_app_config("inbox")])
        self.assertIsInstance(configs[0], InboxConfig)
