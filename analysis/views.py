"""Private frozen proposals and budget controls; workers execute accepted work."""

from datetime import datetime
from decimal import Decimal
from uuid import uuid5

from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from companies.models import Company

from .batches import BatchConditions, BatchConflict, decide_batch, request_batch
from .estimates import EstimateItem, PendingReason, QuantityRange, TokenEstimate, Workload, estimate_batch
from .models import InitialBatch
from .pricing import Rate


def _batches(company):
    return InitialBatch.objects.filter(company_source__company=company).select_related(
        "company_source", "decision",
    ).order_by("company_source_id", "-version")


@never_cache
@login_required
@require_safe
def batch_list(request, pk):
    company = get_object_or_404(Company, pk=pk)
    return render(request, "analysis/batch.html", {
        "company": company, "batches": _batches(company),
    })


def _rebuild_estimate(snapshot):
    """Reproduce rejected terms without selecting new policy, prices or evidence."""
    items, rates = [], []
    for entry in snapshot["eligible"]:
        item = entry["item"]
        load = dict(item["workload"])
        for field in ("instructions", "evidence"):
            value = load[field]
            load[field] = TokenEstimate(QuantityRange(**value["quantity"]), value["method"])
        for field in ("output", "ocr_pages"):
            load[field] = QuantityRange(**load[field])
        load["margin_fraction"] = Decimal(load["margin_fraction"])
        items.append(EstimateItem(item["resource_id"], item["observation_id"], Workload(**load)))
        for value in entry["rates"]:
            rate = Rate(
                model=value["model"], concept=value["concept"], usd=Decimal(value["usd"]),
                effective_from=datetime.fromisoformat(value["effective_from"]),
                effective_until=datetime.fromisoformat(value["effective_until"]),
                reference=value["reference"],
            )
            if rate not in rates:
                rates.append(rate)
    items.extend(EstimateItem(**item) for item in snapshot["pending"])
    return estimate_batch(
        company_id=snapshot["company_id"], model=snapshot["model"], items=tuple(items),
        rates=tuple(rates), at=datetime.fromisoformat(snapshot["priced_at"]),
    )


@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def batch_detail(request, pk, batch_pk):
    company = get_object_or_404(Company, pk=pk)
    batch = get_object_or_404(_batches(company), pk=batch_pk)
    error, status = None, 200
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "request_again":
                if batch.status != "rejected":
                    raise BatchConflict("Only a rejected proposal can be requested again on the same terms.")
                replacement = request_batch(
                    company_source_id=batch.company_source_id,
                    estimate=_rebuild_estimate(batch.estimate),
                    conditions=BatchConditions(**batch.conditions),
                    request_id=uuid5(batch.request_id, "request-again"), previous_id=batch.pk,
                )
                return redirect("analysis:batch", pk=pk, batch_pk=replacement.pk)
            if action not in {"accepted", "rejected"}:
                error, status = "Select a valid batch action.", 400
            else:
                decide_batch(batch_id=batch.pk, company_id=pk, action=action)
                return redirect("analysis:batch", pk=pk, batch_pk=batch.pk)
        except InitialBatch.DoesNotExist:
            raise Http404 from None
        except BatchConflict as conflict:
            error, status = str(conflict), 409
        # A concurrent decision may have changed what the page should offer.
        batch = get_object_or_404(_batches(company), pk=batch_pk)

    latest = _batches(company).filter(company_source_id=batch.company_source_id).first()
    pending = [{**item, "reason_label": PendingReason(item["pending_reason"]).name.replace("_", " ").capitalize()}
               for item in batch.estimate["pending"]]
    return render(request, "analysis/batch.html", {
        "company": company, "batch": batch, "latest": latest,
        "is_latest": latest.pk == batch.pk, "pending": pending,
        "error": error,
    }, status=status)


@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def budget(request, pk):
    from datetime import UTC
    from django.utils import timezone
    from .forms import BudgetIncreaseForm
    from .models import BudgetPeriod, LedgerMovement, MonthlyBudget, PendingReservation
    from .periods import increase_current_limit

    company = get_object_or_404(Company, pk=pk)
    month = timezone.now().astimezone(UTC).date().replace(day=1)
    periods = BudgetPeriod.objects.filter(budget_id="installation").order_by("-month")
    selected = request.GET.get("period")
    if selected:
        if not selected.isdecimal():
            raise Http404
        period = get_object_or_404(periods, pk=selected)
    else:
        period = periods.filter(month=month).first()
    current = period is None or period.month == month
    form = BudgetIncreaseForm(request.POST if request.method == "POST" else None)
    status = 200
    if request.method == "POST":
        if not current:
            form.add_error(None, "Historical periods cannot be changed.")
            status = 400
        elif form.is_valid():
            try:
                increase_current_limit(limit_usd=(
                    None if form.cleaned_data["mode"] == "unlimited" else form.cleaned_data["limit_usd"]
                ))
            except ValueError as error:
                form.add_error(None, str(error))
                status = 400
            else:
                return redirect("analysis:budget", pk=pk)
        else:
            status = 400
    limit = period.limit_usd if period else MonthlyBudget.objects.filter(scope="installation").values_list("limit_usd", flat=True).first()
    if period is None and not MonthlyBudget.objects.exists():
        limit = Decimal(0)
    totals = period.ledger_totals() if period else None
    company_totals = period.ledger_totals(company=company) if period else None
    balance = None if limit is None else limit - (totals.consumed_usd + totals.reserved_usd if totals else 0)
    movements = LedgerMovement.objects.filter(attempt__period=period, attempt__company=company).select_related("attempt").order_by("-recorded_at", "-pk") if period else []
    pending = PendingReservation.objects.filter(company=company, event__period=period, resolved_at__isnull=True).order_by("created_at") if period else []
    return render(request, "analysis/budget.html", {
        "company": company, "period": period, "periods": periods, "month": month,
        "current": current, "limit": limit, "balance": balance, "totals": totals,
        "company_totals": company_totals, "movements": movements, "pending": pending,
        "form": form,
    }, status=status)
