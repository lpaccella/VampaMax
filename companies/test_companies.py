from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import IntegrityError
from django.db.models.deletion import ProtectedError
from django.test import Client, TestCase
from django.urls import reverse

from .models import Company, Domain


COMPANY_NAME = "Bruma Nácar"
INITIAL_DOMAIN = "bruma-nacar.example"
COMPANY_DATA = {"name": COMPANY_NAME, "domain": INITIAL_DOMAIN}


class CompanyTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_user(username="test-owner")

    def setUp(self):
        self.client.force_login(self.owner)
        self.create_url = reverse("companies:create")
        self.list_url = reverse("companies:list")

    def assert_no_company_or_domain(self):
        self.assertFalse(Company.objects.exists())
        self.assertFalse(Domain.objects.exists())

    def test_creates_company_and_opens_its_detail_from_the_list(self):
        response = self.client.post(self.create_url, COMPANY_DATA)

        company = Company.objects.get()
        self.assertEqual(company.name, COMPANY_NAME)
        self.assertEqual(Domain.objects.get().company, company)
        self.assertEqual(company.domains.get().hostname, INITIAL_DOMAIN)
        detail_url = reverse("companies:detail", args=[company.pk])
        self.assertRedirects(response, detail_url)
        self.assertContains(
            self.client.get(self.list_url),
            f'<a href="{detail_url}">{COMPANY_NAME}</a>',
            html=True,
        )
        detail = self.client.get(detail_url)
        self.assertContains(detail, COMPANY_NAME)
        self.assertContains(detail, INITIAL_DOMAIN)

    def test_missing_company_name_or_domain_is_rejected(self):
        for field in COMPANY_DATA:
            with self.subTest(field=field):
                data = COMPANY_DATA.copy()
                del data[field]
                response = self.client.post(self.create_url, data)
                self.assertFormError(response.context["form"], field, "This field is required.")
                self.assert_no_company_or_domain()

    def test_invalid_domain_is_rejected(self):
        for domain in (f"https://{INITIAL_DOMAIN}", "192.0.2.10", "invalid_domain.example"):
            with self.subTest(domain=domain):
                response = self.client.post(self.create_url, COMPANY_DATA | {"domain": domain})
                self.assertFormError(
                    response.context["form"], "domain", "Enter a valid domain name."
                )
                self.assert_no_company_or_domain()

    def test_domain_insert_failure_rolls_back_company(self):
        save_domain = Domain.save

        def save_with_missing_hostname(domain, *args, **kwargs):
            domain.hostname = None
            return save_domain(domain, *args, **kwargs)

        with patch.object(Domain, "save", autospec=True, side_effect=save_with_missing_hostname):
            with self.assertRaises(IntegrityError):
                self.client.post(self.create_url, COMPANY_DATA)

        self.assert_no_company_or_domain()

    def test_list_create_and_detail_require_authentication(self):
        company = Company.objects.create(name=COMPANY_NAME)
        company.domains.create(hostname=INITIAL_DOMAIN)
        detail_url = reverse("companies:detail", args=[company.pk])
        anonymous = Client()
        login_url = reverse("login")

        for url in (self.list_url, self.create_url, detail_url):
            with self.subTest(url=url):
                self.assertRedirects(anonymous.get(url), f"{login_url}?next={url}")
        self.assertRedirects(
            anonymous.post(self.create_url, COMPANY_DATA), f"{login_url}?next={self.create_url}"
        )
        self.assertEqual(Company.objects.count(), 1)

    def test_create_requires_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)

        self.assertEqual(client.post(self.create_url, COMPANY_DATA).status_code, 403)
        self.assert_no_company_or_domain()

    def test_detail_lists_multiple_domains_for_the_selected_company(self):
        company = Company.objects.create(name=COMPANY_NAME)
        company.domains.create(hostname=INITIAL_DOMAIN)
        company.domains.create(hostname="alternate.example")
        other_company = Company.objects.create(name="Other company")
        other_company.domains.create(hostname="other.example")

        detail = self.client.get(reverse("companies:detail", args=[company.pk]))
        self.assertContains(detail, INITIAL_DOMAIN)
        self.assertContains(detail, "alternate.example")
        self.assertNotContains(detail, "other.example")

    def test_same_domain_can_be_used_by_multiple_companies(self):
        self.client.post(self.create_url, COMPANY_DATA)
        self.client.post(self.create_url, COMPANY_DATA | {"name": "Other company"})

        self.assertEqual(Company.objects.count(), 2)
        self.assertEqual(Domain.objects.filter(hostname=INITIAL_DOMAIN).count(), 2)

    def test_linked_domains_protect_company_from_deletion(self):
        company = Company.objects.create(name=COMPANY_NAME)
        company.domains.create(hostname=INITIAL_DOMAIN)

        with self.assertRaises(ProtectedError):
            company.delete()

        self.assertTrue(Company.objects.filter(pk=company.pk).exists())
        self.assertEqual(company.domains.get().hostname, INITIAL_DOMAIN)
