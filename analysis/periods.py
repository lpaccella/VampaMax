from datetime import UTC
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from analysis.models import BudgetPeriod, MonthlyBudget


@transaction.atomic
def open_period(at):
    """Open the installation's UTC month, snapshotting its limit only on creation."""
    if timezone.is_naive(at):
        raise ValueError("A timezone-aware instant is required.")
    month = at.astimezone(UTC).date().replace(day=1)
    budget, _ = MonthlyBudget.objects.get_or_create(scope="installation")
    budget = MonthlyBudget.objects.select_for_update().get(pk=budget.pk)
    period, _ = BudgetPeriod.objects.get_or_create(
        budget=budget, month=month, defaults={"limit_usd": budget.limit_usd}
    )
    return period


def increase_current_limit(*, limit_usd):
    """Raise this month's snapshot; the configured future monthly limit stays put.

    Unlimited requires explicit None. The durable change survives dispatch
    failure and the periodic task recovers it. Historical periods are untouched.
    """
    if limit_usd is not None and (
        not isinstance(limit_usd, Decimal) or not limit_usd.is_finite()
        or limit_usd < 0 or limit_usd >= Decimal(10**14)
        or limit_usd != limit_usd.quantize(Decimal("0.000001"))
    ):
        raise ValueError("Use a nonnegative USD Decimal with at most six decimals, or None.")
    from .dispatch import require_shared_database
    from .resume import resume_pending

    require_shared_database()
    with transaction.atomic():
        period = open_period(timezone.now())
        if period.limit_usd is None and limit_usd is not None or (
            period.limit_usd is not None and limit_usd is not None and limit_usd < period.limit_usd
        ):
            raise ValueError("The current period limit can only increase.")
        period.limit_usd = limit_usd
        period.save(update_fields=["limit_usd"])
        transaction.on_commit(resume_pending)
    return period
