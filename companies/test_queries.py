from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils.html import escape

from .models import Company, CompanyQuery


LITERAL = '\n  "Bruma Nácar"   "guía pública" \t\r\n'
TEMPLATE = '  "{empresa}"  "{dominio}" "guía pública"  '


class CompanyQueryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_user(username="test-owner")
        cls.bruma = Company.objects.create(name="Bruma Nácar")
        cls.orla = Company.objects.create(name="Orla Junco")
        cls.bruma_google = cls.bruma.sources.create(source="google", enabled=True)
        cls.bruma_github = cls.bruma.sources.create(source="github", enabled=False)
        cls.orla_google = cls.orla.sources.create(source="google", enabled=True)

    def setUp(self):
        self.client.force_login(self.owner)
        self.queries_url = reverse("companies:queries", args=[self.bruma.pk])
        self.literal_data = {
            "company_source": self.bruma_google.pk,
            "kind": "literal",
            "original_text": LITERAL,
            "enabled": "on",
        }

    def edit_url(self, query, company):
        return reverse("companies:query_edit", args=[company.pk, query.pk])

    def test_literal_round_trips_with_spaces_and_line_breaks(self):
        detail = self.client.get(reverse("companies:detail", args=[self.bruma.pk]))
        self.assertContains(detail, f'<a href="{self.queries_url}">Manage queries</a>', html=True)

        response = self.client.post(self.queries_url, self.literal_data, follow=True)

        self.assertRedirects(response, self.queries_url)
        query = self.bruma_google.queries.get()
        self.assertEqual(query.kind, CompanyQuery.Kind.LITERAL)
        self.assertEqual(query.original_text, LITERAL)
        self.assertContains(response, f"<pre><code>{escape(LITERAL)}</code></pre>")
        edit_url = self.edit_url(query, self.bruma)
        self.assertContains(response, f'<a href="{edit_url}">Edit query</a>', html=True)
        self.assertEqual(self.client.get(edit_url).context["form"]["original_text"].value(), LITERAL)

        changed_text = '  "Bruma Nácar"    "guía revisada"  '
        response = self.client.post(edit_url, self.literal_data | {"original_text": changed_text})
        self.assertRedirects(response, self.queries_url)
        query.refresh_from_db()
        self.assertEqual(query.original_text, changed_text)

    def test_template_variables_are_persisted_verbatim(self):
        data = self.literal_data | {"kind": "template", "original_text": TEMPLATE}

        self.assertRedirects(self.client.post(self.queries_url, data), self.queries_url)

        query = self.bruma_google.queries.get()
        self.assertEqual(query.kind, CompanyQuery.Kind.TEMPLATE)
        self.assertEqual(query.original_text, TEMPLATE)
        reopened = self.client.get(self.edit_url(query, self.bruma)).context["form"]
        self.assertEqual(reopened["original_text"].value(), TEMPLATE)

    def test_query_enablement_is_independent_of_other_queries_and_source(self):
        data = self.literal_data | {"company_source": self.bruma_github.pk}
        self.client.post(self.queries_url, data)
        first = self.bruma_github.queries.get()
        self.client.post(self.queries_url, data | {"kind": "template", "original_text": TEMPLATE})
        second = self.bruma_github.queries.get(kind=CompanyQuery.Kind.TEMPLATE)
        self.assertTrue(first.enabled)
        edit_url = self.edit_url(first, self.bruma)
        self.assertContains(self.client.get(edit_url), "GitHub (disabled)")

        del data["enabled"]
        self.assertRedirects(self.client.post(edit_url, data), self.queries_url)

        first.refresh_from_db()
        second.refresh_from_db()
        self.bruma_github.refresh_from_db()
        self.assertFalse(first.enabled)
        self.assertTrue(second.enabled)
        self.assertFalse(self.bruma_github.enabled)

    def test_other_company_source_is_rejected_on_create_and_edit(self):
        forged = self.literal_data | {"company_source": self.orla_google.pk}
        error = "Select a valid choice. That choice is not one of the available choices."

        response = self.client.post(self.queries_url, forged)
        self.assertFormError(response.context["form"], "company_source", error)
        self.assertFalse(CompanyQuery.objects.exists())

        self.client.post(self.queries_url, self.literal_data)
        query = CompanyQuery.objects.get()
        edit_url = self.edit_url(query, self.bruma)
        field = self.client.get(edit_url).context["form"].fields["company_source"]
        self.assertCountEqual(field.queryset, [self.bruma_google, self.bruma_github])

        response = self.client.post(edit_url, forged | {"original_text": "changed text"})
        self.assertFormError(response.context["form"], "company_source", error)
        query.refresh_from_db()
        self.assertEqual(query.company_source, self.bruma_google)
        self.assertEqual(query.original_text, LITERAL)

    def test_queries_from_other_companies_are_not_listed_or_editable(self):
        query = self.orla_google.queries.create(kind="literal", original_text="Orla-only query")
        self.assertNotContains(self.client.get(self.queries_url), query.original_text)
        edit_url = self.edit_url(query, self.bruma)

        self.assertEqual(self.client.get(edit_url).status_code, 404)
        self.assertEqual(self.client.post(edit_url, self.literal_data).status_code, 404)
        query.refresh_from_db()
        self.assertEqual(query.original_text, "Orla-only query")
        self.assertEqual(query.company_source, self.orla_google)

    def test_invalid_query_type_is_rejected(self):
        response = self.client.post(self.queries_url, self.literal_data | {"kind": "unknown"})

        self.assertEqual(response.context["form"].errors.as_data()["kind"][0].code, "invalid_choice")
        self.assertFalse(CompanyQuery.objects.exists())

    def test_list_create_and_edit_require_authentication(self):
        query = self.bruma_google.queries.create(kind="literal", original_text=LITERAL)
        anonymous = Client()
        login_url = reverse("login")

        for url in (self.queries_url, self.edit_url(query, self.bruma)):
            with self.subTest(url=url):
                self.assertRedirects(anonymous.get(url), f"{login_url}?next={url}")
                self.assertRedirects(
                    anonymous.post(url, self.literal_data), f"{login_url}?next={url}"
                )
        self.assertEqual(CompanyQuery.objects.count(), 1)

    def test_saving_requires_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)

        self.assertEqual(client.post(self.queries_url, self.literal_data).status_code, 403)
        self.assertFalse(CompanyQuery.objects.exists())
