from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.db import transaction
from django.test import TransactionTestCase

from analysis.budget import ReservationConflict, ReservationStatus, reserve
from analysis.models import (
    BudgetPeriod, CostConcept, LedgerAttempt, LedgerMovement, MonthlyBudget, MovementKind,
)
from analysis.periods import open_period
from companies.models import Company


class ReserveTests(TransactionTestCase):
    def setUp(self):
        MonthlyBudget.objects.create(limit_usd=Decimal("10"))
        self.period = open_period(datetime(2026, 12, 18, tzinfo=UTC))
        self.company = Company.objects.create(name="Fictional Orchard")
        self.terms = dict(
            period_id=self.period.pk, company_id=self.company.pk,
            work_id=uuid4(), attempt_number=1, amounts_usd={CostConcept.AI: Decimal("7")},
        )

    def test_admitted_repeated_and_pending_share_the_installation_balance(self):
        admitted = reserve(**self.terms)
        self.assertEqual(admitted.status, ReservationStatus.ADMITTED)
        self.assertEqual(admitted.available_usd, 3)
        repeated = reserve(**self.terms)
        self.assertEqual(repeated.status, ReservationStatus.REPEATED)
        self.assertEqual(repeated.attempt_id, admitted.attempt_id)
        second = Company.objects.create(name="Fictional Grove")
        pending = reserve(**dict(self.terms, work_id=uuid4(), company_id=second.pk))
        self.assertEqual(pending.status, ReservationStatus.PENDING)
        self.assertIsNone(pending.attempt_id)
        self.assertEqual(pending.available_usd, 3)
        self.assertEqual(LedgerAttempt.objects.count(), 1)
        self.assertEqual(LedgerMovement.objects.count(), 1)
        BudgetPeriod.objects.filter(pk=self.period.pk).update(limit_usd=Decimal("14"))
        resumed = reserve(**dict(self.terms, work_id=uuid4(), company_id=second.pk))
        self.assertEqual(resumed.status, ReservationStatus.ADMITTED)
        self.assertEqual(resumed.available_usd, 0)

    def test_identity_conflicts_reject_changed_terms_without_writes(self):
        reserve(**self.terms)
        other = Company.objects.create(name="Fictional Grove")
        next_period = open_period(datetime(2027, 1, 1, tzinfo=UTC))
        for changed in (
            dict(company_id=other.pk),
            dict(period_id=next_period.pk),
            dict(amounts_usd={CostConcept.AI: Decimal("6")}),
            dict(amounts_usd={CostConcept.OCR: Decimal("7")}),
            dict(amounts_usd={CostConcept.AI: Decimal("7"), CostConcept.OCR: Decimal("0")}),
        ):
            with self.subTest(changed=changed), self.assertRaises(ReservationConflict):
                reserve(**dict(self.terms, **changed))
        self.assertEqual(LedgerMovement.objects.count(), 1)

    def test_unlimited_keeps_reservations(self):
        BudgetPeriod.objects.filter(pk=self.period.pk).update(limit_usd=None)
        result = reserve(**dict(self.terms, amounts_usd={CostConcept.OCR: Decimal("100")}))
        self.assertEqual(result.status, ReservationStatus.ADMITTED)
        self.assertIsNone(result.available_usd)
        self.assertEqual(self.period.ledger_totals().reserved_usd, 100)

    def test_outer_transaction_rollback_removes_attempt_and_movements(self):
        with self.assertRaises(RuntimeError):
            with transaction.atomic():
                self.assertEqual(reserve(**self.terms).status, ReservationStatus.ADMITTED)
                raise RuntimeError("Fictional failure before commit")
        self.assertFalse(LedgerAttempt.objects.exists())
        self.assertFalse(LedgerMovement.objects.exists())
        self.assertEqual(BudgetPeriod.objects.get(pk=self.period.pk).available_usd(), 10)

    def test_failure_during_second_concept_rolls_back_first_concept(self):
        original = LedgerMovement.record

        def record(**kwargs):
            if kwargs["concept"] == CostConcept.OCR:
                raise RuntimeError("Fictional write failure")
            return original(**kwargs)

        with patch.object(LedgerMovement, "record", side_effect=record), self.assertRaises(RuntimeError):
            reserve(**dict(self.terms, amounts_usd={CostConcept.AI: Decimal("3"), CostConcept.OCR: Decimal("2")}))
        self.assertFalse(LedgerAttempt.objects.exists())
        self.assertFalse(LedgerMovement.objects.exists())

    def test_concepts_are_admitted_together_and_rounded_up_individually(self):
        costs = {CostConcept.AI: Decimal("6.9999991"), CostConcept.OCR: Decimal("3.0000001")}
        self.assertEqual(reserve(**dict(self.terms, amounts_usd=costs)).status, ReservationStatus.PENDING)
        self.assertFalse(LedgerMovement.objects.exists())
        costs[CostConcept.OCR] = Decimal("2.999999")
        result = reserve(**dict(self.terms, amounts_usd=costs))
        self.assertEqual(result.available_usd, Decimal("0.000001"))
        self.assertEqual(LedgerMovement.objects.count(), 2)

    def test_settled_reservation_is_repeated_without_reserving_again(self):
        result = reserve(**self.terms)
        LedgerMovement.record(
            attempt=LedgerAttempt.objects.get(pk=result.attempt_id), concept=CostConcept.AI,
            kind=MovementKind.RELEASE, amount_usd=Decimal("7"),
        )
        self.assertEqual(reserve(**self.terms).status, ReservationStatus.REPEATED)
        self.assertEqual(self.period.available_usd(), 10)

    def test_zero_limit_and_invalid_inputs(self):
        BudgetPeriod.objects.filter(pk=self.period.pk).update(limit_usd=0)
        self.assertEqual(reserve(**self.terms).status, ReservationStatus.PENDING)
        for amounts in ({}, {"vm": Decimal(1)}, {CostConcept.AI: 7},
                        {CostConcept.AI: Decimal("-1")}, {CostConcept.AI: Decimal("NaN")},
                        {CostConcept.AI: Decimal("Infinity")}, {CostConcept.AI: Decimal("99999999999999.9999991")}):
            with self.subTest(amounts=amounts), self.assertRaises(ValueError):
                reserve(**dict(self.terms, amounts_usd=amounts))
        self.assertFalse(LedgerMovement.objects.exists())
