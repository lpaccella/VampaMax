from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

from django.db import IntegrityError, transaction
from django.test import TestCase

from analysis.models import (
    BudgetPeriod, CostConcept, LedgerAttempt, LedgerMovement, LedgerTotals,
    MonthlyBudget, MovementKind,
)
from analysis.periods import open_period
from companies.models import Company


class EconomicLedgerTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        MonthlyBudget.objects.create(limit_usd=Decimal("10"))
        cls.period = open_period(datetime(2026, 12, 31, tzinfo=UTC))
        cls.first = Company.objects.create(name="Fictional Orchard")
        cls.second = Company.objects.create(name="Fictional Grove")

    def attempt(self, company, *, period=None, work_id=None, number=1):
        return LedgerAttempt.objects.create(
            company=company, period=period or self.period, work_id=work_id or uuid4(),
            attempt_number=number,
        )

    def post(self, attempt, kind, amount, concept=CostConcept.AI):
        return LedgerMovement.record(
            attempt=attempt, kind=kind, concept=concept, amount_usd=Decimal(amount),
        )

    def test_rebuilds_global_balance_and_two_company_totals_from_persisted_movements(self):
        first = self.attempt(self.first)
        second = self.attempt(self.second)
        self.post(first, MovementKind.RESERVATION, "3")
        self.post(first, MovementKind.CHARGE, "2")
        self.post(first, MovementKind.RELEASE, "1")
        self.post(first, MovementKind.RESERVATION, "0.100001", CostConcept.OCR)
        self.post(second, MovementKind.RESERVATION, "3")
        self.post(second, MovementKind.CHARGE, "3")
        other_month = open_period(datetime(2027, 1, 1, tzinfo=UTC))
        self.post(self.attempt(self.first, period=other_month), MovementKind.RESERVATION, "8")

        period = BudgetPeriod.objects.get(pk=self.period.pk)
        self.assertEqual(period.ledger_totals(company=self.first), LedgerTotals(Decimal("0.100001"), 2))
        self.assertEqual(period.ledger_totals(company=self.second), LedgerTotals(0, 3))
        self.assertEqual(period.ledger_totals(), LedgerTotals(Decimal("0.100001"), 5))
        self.assertEqual(period.available_usd(), Decimal("4.899999"))
        self.assertEqual(other_month.available_usd(), Decimal("2"))

    def test_database_enforces_attempt_and_movement_identity(self):
        first = self.attempt(self.first)
        self.post(first, MovementKind.RESERVATION, "3")
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.post(first, MovementKind.RESERVATION, "4")
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.attempt(self.second, work_id=first.work_id)
        retry = self.attempt(self.first, work_id=first.work_id, number=2)
        self.post(retry, MovementKind.RESERVATION, "1")
        self.assertEqual(self.period.ledger_totals().reserved_usd, 4)

    def test_rounding_at_microdollar_boundaries(self):
        attempt = self.attempt(self.first)
        for kind, raw, expected in (
            (MovementKind.RESERVATION, "0.10000001", "0.100001"),
            (MovementKind.CHARGE, "0.0999995", "0.100000"),
            (MovementKind.ADJUSTMENT, "0.00000249", "0.000002"),
        ):
            with self.subTest(kind=kind):
                entry = self.post(attempt, kind, raw)
                entry.refresh_from_db()
                self.assertEqual(entry.amount_usd, Decimal(expected))
                self.assertEqual(entry.recorded_at.utcoffset(), timedelta(0))
        self.assertEqual(self.period.available_usd(), Decimal("9.899997"))

    def test_late_charge_keeps_original_period_and_exposes_deficit(self):
        attempt = self.attempt(self.first)
        self.post(attempt, MovementKind.RESERVATION, "7")
        self.post(attempt, MovementKind.RELEASE, "7")
        next_period = open_period(datetime(2027, 1, 1, tzinfo=UTC))
        self.post(attempt, MovementKind.ADJUSTMENT, "10.000001")
        self.assertEqual(self.period.available_usd(), Decimal("-0.000001"))
        self.assertEqual(next_period.available_usd(), 10)

    def test_unlimited_period_still_reports_usage(self):
        MonthlyBudget.objects.update(limit_usd=None)
        period = open_period(datetime(2027, 1, 1, tzinfo=UTC))
        attempt = self.attempt(self.first, period=period)
        self.post(attempt, MovementKind.RESERVATION, "7")
        self.post(attempt, MovementKind.CHARGE, "6")
        self.post(attempt, MovementKind.RELEASE, "1")
        self.assertIsNone(period.available_usd())
        self.assertEqual(period.ledger_totals(), LedgerTotals(0, 6))

    def test_database_excludes_search_quotas_infrastructure_and_invalid_movements(self):
        attempt = self.attempt(self.first)
        for concept, kind, amount in (
            ("src", MovementKind.CHARGE, 1),  # Search quota
            ("vm", MovementKind.CHARGE, 1),   # Infrastructure
            (CostConcept.AI, "unknown", 1),
            (CostConcept.OCR, MovementKind.RELEASE, Decimal("-0.000001")),
        ):
            with self.subTest(concept=concept, kind=kind), self.assertRaises(IntegrityError), transaction.atomic():
                LedgerMovement.objects.create(attempt=attempt, concept=concept, kind=kind, amount_usd=amount)
        self.assertEqual(self.period.available_usd(), 10)
