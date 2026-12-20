from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from analysis.budget import reserve, settle
from analysis.models import BudgetPeriod, LedgerMovement, MonthlyBudget
from analysis.periods import open_period
from analysis import test_resume as resume_fixture
from companies.models import Company


class BudgetViewTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(name="Fictional Orchard")
        self.other = Company.objects.create(name="Fictional Other")
        self.owner = get_user_model().objects.create_user(username="fictional-owner")
        self.client.force_login(self.owner)
        self.url = reverse("analysis:budget", args=[self.company.pk])
        MonthlyBudget.objects.create(limit_usd=Decimal(10))
        self.period = open_period(timezone.now())

    def post(self, **data):
        return self.client.post(self.url, {"mode": "finite", "limit_usd": "13", **data})

    def test_authentication_csrf_and_methods(self):
        self.client.logout()
        for method in (self.client.get, self.client.post):
            self.assertEqual(method(self.url).status_code, 302)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)
        self.assertEqual(client.post(self.url, {"mode": "finite", "limit_usd": "13"}).status_code, 403)
        client.get(self.url)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(client.post(self.url, {"mode": "finite", "limit_usd": "13",
                "csrfmiddlewaretoken": client.cookies["csrftoken"].value}).status_code, 302)
        self.period.refresh_from_db()
        self.assertEqual(self.period.limit_usd, 13)
        self.assertEqual(client.put(self.url, HTTP_X_CSRFTOKEN=client.cookies["csrftoken"].value).status_code, 405)

    def test_company_history_and_shared_balance_are_separate(self):
        for company, charge in ((self.company, 6), (self.other, 1)):
            reservation = reserve(period_id=self.period.pk, company_id=company.pk,
                work_id=uuid4(), attempt_number=1, amounts_usd={"ai": Decimal(7 if charge == 6 else 1)})
            settle(attempt_id=reservation.attempt_id, outcome="billed", amounts_usd={"ai": Decimal(charge)})
        before = LedgerMovement.objects.count()
        response = self.client.get(self.url)
        self.assertEqual(response.context["balance"], 3)
        self.assertEqual(response.context["company_totals"].consumed_usd, 6)
        self.assertTrue(all(m.attempt.company_id == self.company.pk for m in response.context["movements"]))
        self.assertEqual(LedgerMovement.objects.count(), before)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertContains(self.client.get(reverse("companies:detail", args=[self.company.pk])), self.url)

    def test_validation_reductions_and_explicit_unlimited(self):
        for data in ({"limit_usd": "9"}, {"limit_usd": "-1"}, {"limit_usd": "NaN"},
                     {"limit_usd": "1.0000001"}, {"limit_usd": ""}, {"mode": "unknown"},
                     {"mode": "unlimited"}, {"limit_usd": "100000000000000"}):
            with self.subTest(data=data):
                self.assertEqual(self.post(**data).status_code, 400)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.post(mode="unlimited", limit_usd="").status_code, 302)
        self.assertContains(self.client.get(self.url), "Unlimited")
        self.assertEqual(self.post().status_code, 400)
        self.assertEqual(MonthlyBudget.objects.get().limit_usd, 10)

    def test_historical_and_invalid_periods_and_missing_company(self):
        month = (self.period.month - timedelta(days=1)).replace(day=1)
        historical = BudgetPeriod.objects.create(budget_id="installation", month=month, limit_usd=5)
        url = f"{self.url}?period={historical.pk}"
        self.assertContains(self.client.get(url), "Historical periods are read-only")
        self.assertEqual(self.client.post(url, {"mode": "finite", "limit_usd": "13"}).status_code, 400)
        historical.refresh_from_db()
        self.assertEqual(historical.limit_usd, 5)
        for value in ("invalid", "999999"):
            self.assertEqual(self.client.get(f"{self.url}?period={value}").status_code, 404)
        self.assertEqual(self.client.get(reverse("analysis:budget", args=[999999])).status_code, 404)

    def test_zero_and_empty_current_period_are_finite_without_get_writes(self):
        BudgetPeriod.objects.all().delete()
        MonthlyBudget.objects.all().delete()
        response = self.client.get(self.url)
        self.assertEqual(response.context["balance"], 0)
        self.assertNotContains(response, "<dd>Unlimited</dd>")
        self.assertFalse(BudgetPeriod.objects.exists())
        self.assertFalse(MonthlyBudget.objects.exists())


class BudgetResumeViewTests(TransactionTestCase):
    # Reuse the controlled execution fixture, without inheriting its test suite.
    for _name in ("clean_queue", "configured_query", "reference", "changed", "start_query", "page",
                  "observe", "resource", "price", "context", "attempt", "respond", "finish_queue",
                  "deliver", "tick", "assert_once"):
        locals()[_name] = getattr(resume_fixture.ResumeTests, _name)
    del _name

    def setUp(self):
        resume_fixture.ResumeTests.setUp(self)
        self.owner = get_user_model().objects.create_user(username="fictional-owner")
        self.client.force_login(self.owner)
        self.url = reverse("analysis:budget", args=[self.company.pk])

    def test_post_increase_commits_resume_and_delivery_leaves_zero(self):
        response = self.client.get(self.url)
        self.assertEqual(response.context["balance"], 4)
        self.assertEqual(len(response.context["pending"]), 1)
        previous_queue = self.waiting.queue_id
        self.assertEqual(self.client.post(self.url, {"mode": "finite", "limit_usd": "13"}).status_code, 302)
        self.waiting.refresh_from_db()
        self.assertNotEqual(self.waiting.queue_id, previous_queue)
        self.assertEqual(self.deliver().status, "completed")
        self.old.refresh_from_db()
        self.assert_once(self.old, Decimal(0))
        response = self.client.get(self.url)
        self.assertEqual(response.context["balance"], 0)
        self.assertEqual(response.context["totals"].consumed_usd, 13)
        self.assertEqual(len(response.context["pending"]), 0)
