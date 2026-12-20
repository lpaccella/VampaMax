from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.db import transaction
from django.test import TransactionTestCase

from analysis.budget import (
    ReservationConflict, ReservationStatus, SettlementConflict, SettlementStatus,
    reserve, settle,
)
from analysis.models import BudgetPeriod, LedgerMovement, MonthlyBudget, MovementKind
from analysis.periods import open_period
from companies.models import Company


class SettlementTests(TransactionTestCase):
    def setUp(self):
        MonthlyBudget.objects.create(limit_usd=Decimal("10"))
        self.period = open_period(datetime(2026, 12, 18, tzinfo=UTC))
        self.company = Company.objects.create(name="Fictional Orchard")
        self.terms = dict(
            period_id=self.period.pk, company_id=self.company.pk,
            work_id=uuid4(), attempt_number=1, amounts_usd={"ai": Decimal("7")},
        )
        self.attempt_id = reserve(**self.terms).attempt_id

    def bill(self, value, **kwargs):
        return settle(attempt_id=self.attempt_id, outcome="billed",
                      amounts_usd={"ai": Decimal(value)}, **kwargs)

    def amounts(self):
        return dict(LedgerMovement.objects.filter(attempt_id=self.attempt_id)
                    .values_list("kind", "amount_usd"))

    def test_consumption_releases_difference_and_duplicate_posts_once(self):
        result = self.bill("6")
        self.assertEqual(result.status, SettlementStatus.RECONCILED)
        self.assertEqual(result.available_usd, 4)
        self.assertFalse(result.retry_allowed)
        self.assertEqual(self.amounts(), {"reservation": 7, "charge": 6, "release": 1})
        self.assertEqual(self.bill("6").status, SettlementStatus.REPEATED)
        self.assertEqual(LedgerMovement.objects.count(), 3)
        self.assertEqual(BudgetPeriod.objects.get(pk=self.period.pk).ledger_totals().reserved_usd, 0)

    def test_pre_send_cancellation_is_idempotent_and_permits_new_attempt(self):
        result = settle(attempt_id=self.attempt_id, outcome="not_sent")
        self.assertTrue(result.retry_allowed)
        self.assertEqual(result.available_usd, 10)
        self.assertEqual(self.amounts(), {"reservation": 7, "release": 7})
        self.assertEqual(settle(attempt_id=self.attempt_id, outcome="not_sent").status,
                         SettlementStatus.REPEATED)
        self.assertEqual(reserve(**dict(self.terms, attempt_number=2)).status, ReservationStatus.ADMITTED)

    def test_possible_send_survives_reread_and_blocks_retries_until_billing(self):
        for _ in range(2):
            result = settle(attempt_id=self.attempt_id, outcome="possibly_sent")
            self.assertEqual(result.status, SettlementStatus.PENDING)
            self.assertFalse(result.retry_allowed)
            self.assertEqual(result.available_usd, 3)
        self.assertEqual(self.amounts(), {"reservation": 7})
        with self.assertRaises(ReservationConflict):
            reserve(**dict(self.terms, attempt_number=2))
        self.bill("6")
        self.assertEqual(settle(attempt_id=self.attempt_id, outcome="possibly_sent").status,
                         SettlementStatus.REPEATED)

    def test_excess_charge_keeps_deficit_and_blocks_new_spending(self):
        self.bill("11")
        self.assertEqual(self.amounts(), {"reservation": 7, "charge": 7, "release": 0, "adjustment": 4})
        self.assertEqual(self.period.available_usd(), -1)
        self.assertEqual(self.bill("11").status, SettlementStatus.REPEATED)
        self.assertEqual(reserve(**dict(self.terms, work_id=uuid4())).status, ReservationStatus.PENDING)

    def test_late_billing_after_release_stays_in_original_period(self):
        settle(attempt_id=self.attempt_id, outcome="not_sent")
        next_period = open_period(datetime(2027, 1, 1, tzinfo=UTC))
        self.bill("6")
        self.assertEqual(self.amounts(), {"reservation": 7, "release": 7, "adjustment": 6})
        self.assertEqual(self.period.available_usd(), 4)
        self.assertEqual(next_period.available_usd(), 10)
        self.assertEqual(self.bill("6").status, SettlementStatus.REPEATED)

    def test_late_higher_final_total_posts_one_correction(self):
        self.bill("6")
        self.bill("8")
        self.assertEqual(self.amounts()["adjustment"], 2)
        self.assertEqual(self.period.available_usd(), 2)
        self.assertEqual(self.bill("8").status, SettlementStatus.REPEATED)
        for value in ("7", "9"):
            with self.assertRaises(SettlementConflict):
                self.bill(value)
        with self.assertRaises(SettlementConflict):
            settle(attempt_id=self.attempt_id, outcome="not_sent")

    def test_rounding_zero_usage_and_invalid_evidence(self):
        self.bill("0.0000005")
        self.assertEqual(self.amounts()["charge"], Decimal("0.000001"))
        self.assertEqual(self.amounts()["release"], Decimal("6.999999"))
        for costs in ({}, {"ocr": Decimal(1)}, {"ai": 1},
                      {"ai": Decimal("-1")}, {"ai": Decimal("NaN")}):
            with self.subTest(costs=costs), self.assertRaises(ValueError):
                settle(attempt_id=self.attempt_id, outcome="billed", amounts_usd=costs)
        with self.assertRaises(ValueError):
            settle(attempt_id=self.attempt_id, outcome="not_sent", amounts_usd={})

    def test_zero_bill_closes_reservation(self):
        self.bill("0")
        self.assertEqual(self.amounts(), {"reservation": 7, "charge": 0, "release": 7})
        self.assertEqual(self.bill("0").status, SettlementStatus.REPEATED)

    def test_multi_concept_failure_and_outer_rollback_preserve_reservation(self):
        other = reserve(**dict(self.terms, work_id=uuid4(), amounts_usd={"ai": Decimal(1), "ocr": Decimal(1)}))
        original = LedgerMovement.record

        def record(**kwargs):
            if kwargs["concept"] == "ocr":
                raise RuntimeError("Fictional storage failure")
            return original(**kwargs)

        with patch.object(LedgerMovement, "record", side_effect=record), self.assertRaises(RuntimeError):
            settle(attempt_id=other.attempt_id, outcome="billed",
                   amounts_usd={"ai": Decimal("0.5"), "ocr": Decimal("0.5")})
        self.assertEqual(LedgerMovement.objects.filter(attempt_id=other.attempt_id).count(), 2)
        with self.assertRaises(RuntimeError):
            with transaction.atomic():
                self.bill("6")
                raise RuntimeError("Fictional failure before commit")
        self.assertEqual(self.amounts(), {"reservation": 7})
