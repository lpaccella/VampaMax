from django.apps import apps
from django.test import SimpleTestCase

from analysis.apps import AnalysisConfig


class AnalysisSetupTests(SimpleTestCase):
    def test_analysis_config_is_registered(self):
        self.assertIsInstance(apps.get_app_config("analysis"), AnalysisConfig)
