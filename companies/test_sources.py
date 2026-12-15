from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import Client, TestCase
from django.urls import reverse

from .models import Company, CompanySource


SOURCE_IDS = ["google", "github", "gitlab", "postman", "shodan", "grayhatwarfare", "urlscan", "wayback"]


class CompanySourcesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_user(username="test-owner")
        cls.bruma = Company.objects.create(name="Bruma Nácar")
        cls.orla = Company.objects.create(name="Orla Junco")

    def setUp(self):
        self.client.force_login(self.owner)
        self.bruma_edit = reverse("companies:sources", args=[self.bruma.pk])
        self.bruma_detail = reverse("companies:detail", args=[self.bruma.pk])
        self.orla_edit = reverse("companies:sources", args=[self.orla.pk])

    def assert_enabled_sources(self, company, *sources):
        self.assertCountEqual(
            company.sources.filter(enabled=True).values_list("source", flat=True), sources
        )

    def test_all_eight_sources_are_available_and_can_be_saved(self):
        detail = self.client.get(self.bruma_detail)
        self.assertContains(detail, f'<a href="{self.bruma_edit}">Edit sources</a>', html=True)
        self.assertContains(detail, "No sources enabled.")
        form = self.client.get(self.bruma_edit).context["form"]
        self.assertEqual([source for source, _ in form.fields["sources"].choices], SOURCE_IDS)
        self.assertEqual(form["sources"].value(), [])

        response = self.client.post(self.bruma_edit, {"sources": SOURCE_IDS}, follow=True)
        self.assertRedirects(response, self.bruma_detail)
        self.assertContains(response, "<li>GrayHatWarfare</li>", html=True)
        self.assert_enabled_sources(self.bruma, *SOURCE_IDS)
        reopened = self.client.get(self.bruma_edit).context["form"]
        self.assertCountEqual(reopened["sources"].value(), SOURCE_IDS)

    def test_unknown_source_is_rejected_without_overwriting_selection(self):
        self.bruma.sources.create(source="github", enabled=True)

        response = self.client.post(self.bruma_edit, {"sources": ["gitlab", "unknown"]})

        self.assertEqual(response.context["form"].errors.as_data()["sources"][0].code, "invalid_choice")
        self.assert_enabled_sources(self.bruma, "github")
        self.assertFalse(self.bruma.sources.filter(source="gitlab").exists())

    def test_database_rejects_unknown_source_id(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            CompanySource.objects.create(company=self.bruma, source="unknown", enabled=True)

    def test_database_enforces_uniqueness_per_company(self):
        self.bruma.sources.create(source="github", enabled=True)
        self.orla.sources.create(source="github", enabled=True)

        with self.assertRaises(IntegrityError), transaction.atomic():
            self.bruma.sources.create(source="github", enabled=False)

    def test_changing_selection_leaves_other_company_intact(self):
        self.client.post(self.bruma_edit, {"sources": ["github", "grayhatwarfare"]})
        self.client.post(self.orla_edit, {"sources": ["github", "wayback"]})
        github = self.bruma.sources.get(source="github")

        response = self.client.post(
            self.bruma_edit, {"sources": ["grayhatwarfare", "urlscan"]}, follow=True
        )

        self.assertRedirects(response, self.bruma_detail)
        self.assertContains(response, "<li>urlscan.io</li>", html=True)
        self.assertNotContains(response, "<li>GitHub</li>", html=True)
        self.assert_enabled_sources(self.bruma, "grayhatwarfare", "urlscan")
        self.assert_enabled_sources(self.orla, "github", "wayback")
        github.refresh_from_db()
        self.assertFalse(github.enabled)
        orla_form = self.client.get(self.orla_edit).context["form"]
        self.assertCountEqual(orla_form["sources"].value(), ["github", "wayback"])

        self.client.post(self.bruma_edit, {"sources": ["github"]})
        github.refresh_from_db()
        self.assertTrue(github.enabled)
        self.assert_enabled_sources(self.bruma, "github")

    def test_unchecking_every_source_disables_all_sources_for_one_company(self):
        self.bruma.sources.create(source="google", enabled=True)
        self.orla.sources.create(source="google", enabled=True)

        response = self.client.post(self.bruma_edit, {}, follow=True)

        self.assertRedirects(response, self.bruma_detail)
        self.assertContains(response, "No sources enabled.")
        self.assert_enabled_sources(self.bruma)
        self.assert_enabled_sources(self.orla, "google")

    def test_editing_requires_authentication(self):
        anonymous = Client()
        login_url = f"{reverse('login')}?next={self.bruma_edit}"

        self.assertRedirects(anonymous.get(self.bruma_edit), login_url)
        self.assertRedirects(anonymous.post(self.bruma_edit, {"sources": ["github"]}), login_url)
        self.assert_enabled_sources(self.bruma)

    def test_saving_requires_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)

        self.assertEqual(client.post(self.bruma_edit, {"sources": ["github"]}).status_code, 403)
        self.assert_enabled_sources(self.bruma)
