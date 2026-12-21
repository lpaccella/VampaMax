from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal, localcontext
from enum import StrEnum
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from analysis.models import (
    BudgetExhaustionEvent, PendingReservation,
    BudgetPeriod, CostConcept, LedgerAttempt, LedgerMovement, MonthlyBudget, MovementKind,
)
from notifications.events import record_budget_exhaustion


class ReservationStatus(StrEnum):
    ADMITTED = "admitted"
    REPEATED = "repeated"
    PENDING = "pending"


@dataclass(frozen=True)
class ReservationResult:
    status: ReservationStatus
    attempt_id: int | None
    available_usd: Decimal | None


class ReservationConflict(ValueError):
    """The persisted identity belongs to different reservation terms."""


def _resolve_wait(work_id, attempt_number):
    # Caller holds the installation lock, including across period changes.
    wait = PendingReservation.objects.filter(
        work_id=work_id, attempt_number=attempt_number, resolved_at__isnull=True,
    ).first()
    if wait is None:
        return
    now = timezone.now()
    wait.resolved_at = now
    wait.save(update_fields=["resolved_at"])
    if not wait.event.waiting_work.filter(resolved_at__isnull=True).exists():
        BudgetExhaustionEvent.objects.filter(pk=wait.event_id).update(resolved_at=now)


def reserve(*, period_id, company_id, work_id, attempt_number, amounts_usd):
    """Atomically reserve the complete AI/OCR maximum for one stable attempt.

    amounts_usd maps CostConcept values to nonnegative Decimal maxima. Terms
    compare at the ledger's six-decimal precision. A pending result persists its wait and episode but posts no ledger movements
    and may be submitted again after the balance changes. A repeated result
    identifies an existing reservation, including one already settled.

    The caller must wait for its outer transaction to commit before spending.
    """
    work_id = UUID(str(work_id))
    if type(attempt_number) is not int or attempt_number < 1:
        raise ValueError("A positive integer attempt number is required.")
    if not amounts_usd or any(concept not in CostConcept.values for concept in amounts_usd):
        raise ValueError("At least one AI/OCR maximum is required.")
    maxima = {}
    with localcontext() as context:
        context.prec = 32
        for concept, amount in amounts_usd.items():
            if (
                not isinstance(amount, Decimal) or not amount.is_finite()
                or amount < 0 or amount >= Decimal(10**14)
            ):
                raise ValueError("Each maximum must be a finite nonnegative Decimal below 10**14.")
            maximum = amount.quantize(Decimal("0.000001"), rounding=ROUND_CEILING)
            if maximum >= Decimal(10**14):
                raise ValueError("The rounded maximum exceeds ledger precision.")
            maxima[concept] = maximum
        required = sum(maxima.values(), Decimal(0))

    with transaction.atomic():
        # The installation lock also serializes identity checks across months.
        MonthlyBudget.objects.select_for_update().get(scope="installation")
        period = BudgetPeriod.objects.select_for_update().get(pk=period_id)
        attempt = LedgerAttempt.objects.filter(
            work_id=work_id, attempt_number=attempt_number,
        ).first()
        if attempt is not None:
            previous = dict(LedgerMovement.objects.filter(
                attempt=attempt, kind=MovementKind.RESERVATION,
            ).values_list("concept", "amount_usd"))
            if attempt.period_id != period.pk or attempt.company_id != company_id or previous != maxima:
                raise ReservationConflict("The attempt identity has different reservation terms.")
            _resolve_wait(work_id, attempt_number)
            return ReservationResult(
                ReservationStatus.REPEATED, attempt.pk, period.available_usd(),
            )

        # An unresolved delivery must be reconciled before another attempt.
        for previous_attempt in LedgerAttempt.objects.filter(work_id=work_id):
            movements = list(LedgerMovement.objects.filter(attempt=previous_attempt))
            for reservation in movements:
                if reservation.kind == MovementKind.RESERVATION and not any(
                    entry.concept == reservation.concept
                    and entry.kind in (MovementKind.CHARGE, MovementKind.RELEASE)
                    for entry in movements
                ):
                    raise ReservationConflict("An earlier attempt still requires reconciliation.")

        existing = PendingReservation.objects.filter(
            work_id=work_id, attempt_number=attempt_number,
        ).first()
        if existing is not None and existing.company_id != company_id:
            raise ReservationConflict("The pending work belongs to another company.")
        available = period.available_usd()
        if available is not None and required > available:
            if existing is not None and existing.event.period_id != period.pk:
                _resolve_wait(work_id, attempt_number)
            event, created = BudgetExhaustionEvent.objects.get_or_create(
                period=period, resolved_at__isnull=True,
            )
            PendingReservation.objects.update_or_create(
                work_id=work_id, attempt_number=attempt_number,
                defaults={"company_id": company_id, "event": event,
                          "amounts_usd": {key: str(value) for key, value in maxima.items()},
                          "resolved_at": None},
            )
            if created:
                record_budget_exhaustion(exhaustion=event)
            return ReservationResult(ReservationStatus.PENDING, None, available)

        _resolve_wait(work_id, attempt_number)
        attempt = LedgerAttempt.objects.create(
            period=period, company_id=company_id, work_id=work_id,
            attempt_number=attempt_number,
        )
        for concept, maximum in maxima.items():
            LedgerMovement.record(
                attempt=attempt, concept=concept, kind=MovementKind.RESERVATION,
                amount_usd=maximum,
            )
        return ReservationResult(
            ReservationStatus.ADMITTED, attempt.pk, period.available_usd(),
        )


class SettlementOutcome(StrEnum):
    NOT_SENT = "not_sent"
    POSSIBLY_SENT = "possibly_sent"
    BILLED = "billed"


class SettlementStatus(StrEnum):
    RECONCILED = "reconciled"
    REPEATED = "repeated"
    PENDING = "pending_reconciliation"


@dataclass(frozen=True)
class SettlementResult:
    status: SettlementStatus
    attempt_id: int
    available_usd: Decimal | None
    retry_allowed: bool


class SettlementConflict(ValueError):
    """The evidence conflicts with the movements already posted."""


def settle(*, attempt_id, outcome, amounts_usd=None):
    """Reconcile trusted transport/billing evidence for the original attempt.

    Billed amounts are complete final totals for every reserved concept. A later
    higher bill can post one additional adjustment per concept. Conflicting
    evidence requires manual review. Possible delivery keeps the open reservation
    as the durable pending state and prohibits a new attempt of the same work.
    """
    outcome = SettlementOutcome(outcome)
    amounts = {}
    if outcome == SettlementOutcome.BILLED:
        if not amounts_usd or any(key not in CostConcept.values for key in amounts_usd):
            raise ValueError("Complete AI/OCR billed totals are required.")
        with localcontext() as context:
            context.prec = 32
            for concept, value in amounts_usd.items():
                if (
                    not isinstance(value, Decimal) or not value.is_finite()
                    or value < 0 or value >= Decimal(10**14)
                ):
                    raise ValueError("A finite nonnegative Decimal billed total is required.")
                rounded = value.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
                if rounded >= Decimal(10**14):
                    raise ValueError("The billed total exceeds ledger precision.")
                amounts[concept] = rounded
    elif amounts_usd is not None:
        raise ValueError("Only billing evidence accepts amounts.")

    with transaction.atomic():
        MonthlyBudget.objects.select_for_update().get(scope="installation")
        attempt = LedgerAttempt.objects.get(pk=attempt_id)
        period = BudgetPeriod.objects.select_for_update().get(pk=attempt.period_id)
        entries = {
            (entry.concept, entry.kind): entry
            for entry in LedgerMovement.objects.filter(attempt=attempt)
        }
        maxima = {
            concept: entry.amount_usd for (concept, kind), entry in entries.items()
            if kind == MovementKind.RESERVATION
        }
        if not maxima or (outcome == SettlementOutcome.BILLED and amounts.keys() != maxima.keys()):
            raise SettlementConflict("Billing must cover exactly the reserved concepts.")
        changed = False
        for concept, maximum in maxima.items():
            charge = entries.get((concept, MovementKind.CHARGE))
            release = entries.get((concept, MovementKind.RELEASE))
            adjustment = entries.get((concept, MovementKind.ADJUSTMENT))
            if outcome == SettlementOutcome.POSSIBLY_SENT:
                continue
            if outcome == SettlementOutcome.NOT_SENT:
                if charge is not None or adjustment is not None:
                    raise SettlementConflict("Billing already exists for this attempt.")
                movements = {} if release is not None else {MovementKind.RELEASE: maximum}
            else:
                actual = amounts[concept]
                consumed = sum((entry.amount_usd for entry in (charge, adjustment) if entry), Decimal(0))
                if charge is not None or release is not None:
                    if actual < consumed or (actual != consumed and adjustment is not None):
                        raise SettlementConflict("The billed total conflicts with posted usage.")
                    movements = {}
                    if actual > consumed or (charge is None and adjustment is None):
                        movements[MovementKind.ADJUSTMENT] = actual - consumed
                else:
                    covered = min(actual, maximum)
                    movements = {
                        MovementKind.CHARGE: covered,
                        MovementKind.RELEASE: maximum - covered,
                    }
                    if actual > maximum:
                        movements[MovementKind.ADJUSTMENT] = actual - maximum
            for kind, amount in movements.items():
                LedgerMovement.record(attempt=attempt, concept=concept, kind=kind, amount_usd=amount)
                changed = True

        pending = outcome == SettlementOutcome.POSSIBLY_SENT and any(
            (concept, MovementKind.CHARGE) not in entries
            and (concept, MovementKind.RELEASE) not in entries for concept in maxima
        )
        status = SettlementStatus.RECONCILED if changed else SettlementStatus.REPEATED
        if pending:
            status = SettlementStatus.PENDING
        return SettlementResult(
            status, attempt.pk, period.available_usd(),
            outcome == SettlementOutcome.NOT_SENT,
        )
