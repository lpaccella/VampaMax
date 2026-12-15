import json
from hashlib import sha256
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from procrastinate.contrib.django.models import ProcrastinateJob

from companies.credentials import encrypt_credential
from companies.models import Company, CompanyQuery, CompanySourceCredential, Source

from .connectors.contracts import PageReasonCode
from .models import SearchCoverage, SearchRun, SearchRunStatus
from .runner import create_search_run
from .tasks import run_search_page


class InventoryActionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_user(username="fixture-owner")
        cls.company = Company.objects.create(name="Bruma")
        cls.source = cls.company.sources.create(source=Source.GRAYHATWARFARE, enabled=True)
        cls.query = cls.source.queries.create(
            kind=CompanyQuery.Kind.LITERAL, original_text="Fixture.txt", enabled=True,
        )
        cls.token = "fictional-owner-token"
        cls.credential = CompanySourceCredential.objects.create(
            company_source=cls.source, ciphertext=encrypt_credential(cls.token)
        )

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        self.list_url = reverse("companies:inventory", args=[self.company.pk])
        self.start_url = reverse("companies:inventory_start", args=[self.company.pk, self.source.pk])
        self.listing = self.client.get(self.list_url)
        self.csrf = self.client.cookies["csrftoken"].value
        self.jobs = ProcrastinateJob.objects.filter(task_name=run_search_page.name)
        self.reader = self.enterContext(patch("inventory.connectors.grayhatwarfare.read_page"))
        self.addCleanup(self.reader.assert_not_called)

    def paused_search(self, reason=PageReasonCode.ACCESS_DENIED):
        run = create_search_run(self.source.pk)
        run.status = SearchRunStatus.PAUSED
        run.request_count = 2
        run.coverage = SearchCoverage.PARTIAL
        run.reason_code = reason.value
        run.save()
        query = run.queries.get()
        query.position = 7
        query.pages_processed = 1
        query.save()
        return run, reverse("companies:inventory_resume", args=[self.company.pk, run.pk])

    def submit(self, url, **fields):
        response = self.client.post(url, {"csrfmiddlewaretoken": self.csrf, **fields}, follow=True)
        self.assertEqual(response.redirect_chain, [(self.list_url, 302)])
        self.assertNotContains(response, self.token)
        self.assertNotIn(self.token, str(dict(self.client.session)))
        return response

    def test_both_actions_require_post_session_and_csrf(self):
        run, resume_url = self.paused_search()
        anonymous = Client(enforce_csrf_checks=True)
        anonymous.get(reverse("login"))
        for url in (self.start_url, resume_url):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 405)
                self.assertEqual(self.client.post(url).status_code, 403)
                response = anonymous.post(
                    url, {"csrfmiddlewaretoken": anonymous.cookies["csrftoken"].value}
                )
                self.assertRedirects(response, f"{reverse('login')}?next={url}")
        run.refresh_from_db()
        self.assertEqual(run.status, SearchRunStatus.PAUSED)
        self.assertEqual(SearchRun.objects.count(), 1)
        self.assertFalse(self.jobs.exists())

    def test_double_start_reports_active_and_queues_once(self):
        self.assertContains(self.listing, f'action="{self.start_url}"')
        self.assertContains(self.listing, 'name="csrfmiddlewaretoken"')
        first = self.submit(self.start_url)
        run = SearchRun.objects.get()
        self.assertContains(first, f"Search #{run.pk} queued.")
        self.assertContains(first, "<dd>Queued</dd>", html=True)
        self.assertContains(self.submit(self.start_url), "already active")
        self.assertEqual(SearchRun.objects.count(), 1)
        self.assertEqual(self.jobs.get().args["search_run_id"], run.pk)

    def test_resume_queues_same_run_and_saved_checkpoint_once(self):
        run, url = self.paused_search()
        self.assertContains(self.client.get(self.list_url), f'action="{url}"')
        self.assertContains(self.submit(url), f"Search #{run.pk} queued from its saved position.")
        self.assertContains(self.submit(url), "Only a paused search")
        self.assertEqual(self.jobs.get().args, {
            "search_run_id": run.pk, "query_id": run.queries.get().pk,
            "expected_position": 7, "expected_request_count": 2,
        })
        self.assertEqual(SearchRun.objects.get().status, SearchRunStatus.QUEUED)
        self.assertEqual(run.queries.get().pages_processed, 1)

    def test_missing_credential_explained_for_both_actions(self):
        self.credential.delete()
        self.assertContains(self.submit(self.start_url), "Configure a credential")
        self.assertFalse(SearchRun.objects.exists())
        run, url = self.paused_search()
        self.assertContains(self.submit(url), "Configure a credential")
        run.refresh_from_db()
        self.assertEqual(run.status, SearchRunStatus.PAUSED)
        self.assertFalse(self.jobs.exists())

    def test_quota_requires_available_approved_request_at_saved_position(self):
        run, url = self.paused_search(PageReasonCode.QUOTA_EXHAUSTED)
        scope = {
            "company_id": self.company.pk, "company_query_id": self.query.pk,
            "credential_sha256": sha256(self.credential.ciphertext).hexdigest(),
            "effective_query": "Fixture.txt", "bucket_filter": "fixture.example",
            "storage_type": "aws", "bucket": "fixture", "path": "Fixture.txt",
            "page_limit": 1, "max_offset": 7, "max_requests": 2,
        }
        with override_settings(INVENTORY_REAL_ENABLED=True, INVENTORY_APPROVED_SCOPE=json.dumps(scope)):
            self.assertContains(self.submit(url), "Available quota for another request")
        self.assertEqual(SearchRun.objects.get().status, SearchRunStatus.PAUSED)
        self.assertFalse(self.jobs.exists())
        scope["max_requests"] = 3
        with override_settings(INVENTORY_REAL_ENABLED=True, INVENTORY_APPROVED_SCOPE=json.dumps(scope)):
            self.assertContains(self.submit(url), "queued from its saved position")
        self.assertEqual(self.jobs.get().args["search_run_id"], run.pk)

    def test_actions_reject_another_companys_identifiers(self):
        other = Company.objects.create(name="Other")
        run, _ = self.paused_search()
        for name, identifier in (("inventory_start", self.source.pk), ("inventory_resume", run.pk)):
            url = reverse(f"companies:{name}", args=[other.pk, identifier])
            self.assertEqual(self.client.post(url, {"csrfmiddlewaretoken": self.csrf}).status_code, 404)
        self.assertEqual(SearchRun.objects.get().status, SearchRunStatus.PAUSED)
        self.assertFalse(self.jobs.exists())
