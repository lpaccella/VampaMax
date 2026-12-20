from datetime import UTC, date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.db import IntegrityError, transaction
from django.test import TestCase

from analysis.models import BudgetPeriod, MonthlyBudget
from analysis.periods import open_period


class BudgetPeriodTests(TestCase):
    instant = datetime(2026, 12, 31, 23, 59, 59, tzinfo=UTC)

    def test_reopening_preserves_the_original_limit_and_database_identity(self):
        budget = MonthlyBudget.objects.create(limit_usd=Decimal("123.000001"))
        first = open_period(self.instant)
        MonthlyBudget.objects.update(limit_usd=Decimal("456.000002"))
        reopened = open_period(self.instant)
        self.assertEqual(reopened.pk, first.pk)
        self.assertEqual(reopened.limit_usd, Decimal("123.000001"))
        with self.assertRaises(IntegrityError), transaction.atomic():
            BudgetPeriod.objects.create(budget=budget, month=first.month)

    def test_new_month_starts_at_midnight_utc(self):
        paris = ZoneInfo("Europe/Paris")
        december = open_period(datetime(2027, 1, 1, 0, 59, 59, 999999, tzinfo=paris))
        MonthlyBudget.objects.update(limit_usd=Decimal("0.000001"))
        january = open_period(datetime(2027, 1, 1, 1, 0, tzinfo=paris))
        self.assertEqual(december.month, date(2026, 12, 1))
        self.assertEqual(january.month, date(2027, 1, 1))
        self.assertEqual(january.limit_usd, Decimal("0.000001"))

    def test_zero_is_finite_and_unlimited_is_explicit(self):
        self.assertEqual(open_period(self.instant).limit_usd, Decimal("0"))
        MonthlyBudget.objects.update(limit_usd=None)
        self.assertIsNone(open_period(datetime(2027, 1, 1, tzinfo=UTC)).limit_usd)

    def test_database_rejects_negative_limits_for_budget_and_period(self):
        period = open_period(self.instant)
        for instance in (period, period.budget):
            with self.subTest(model=type(instance)), self.assertRaises(IntegrityError), transaction.atomic():
                type(instance).objects.filter(pk=instance.pk).update(limit_usd=Decimal("-0.000001"))

    def test_database_rejects_other_scopes_and_noncanonical_months(self):
        period = open_period(self.instant)
        with self.assertRaises(IntegrityError), transaction.atomic():
            MonthlyBudget.objects.create(scope="company")
        with self.assertRaises(IntegrityError), transaction.atomic():
            BudgetPeriod.objects.create(budget=period.budget, month=date(2026, 12, 2))

    def test_naive_instants_are_rejected(self):
        with self.assertRaises(ValueError):
            open_period(datetime(2027, 1, 1))
