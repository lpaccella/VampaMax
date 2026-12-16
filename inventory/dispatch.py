from datetime import UTC, date, datetime

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Case, When
from django.utils import timezone

from companies.calendar import INTERVALS, next_due_at
from companies.models import Company, Source

from .models import MonitorCycle, MonitorParticipation, MonitorParticipationStatus, SearchRunOrigin
from .services import start_search


_RETRYABLE_START_REASONS = {
    "active_search",
    "ambiguous_domain",
    "missing_domain",
    "no_enabled_queries",
    "invalid_template",
    "unknown_variable",
    "invalid_query_kind",
}


def _due_window(company, now):
    due_at = company.monitor_next_due_at
    interval = company.monitoring_interval
    if interval in INTERVALS:
        step = INTERVALS[interval]
        latest = due_at + ((now - due_at) // step) * step
        return latest, latest + step

    # The calendar helper uses only the local day and time from the original anchor.
    anchor = datetime.combine(date(2000, 1, company.monitor_anchor_day), company.monitor_anchor_time)
    following = next_due_at(due_at, company.time_zone, interval, anchor)
    while following <= now:
        due_at = following
        following = next_due_at(due_at, company.time_zone, interval, anchor)
    return due_at, following


def claim_due_cycles(*, clock=timezone.now, batch_size=50):
    """Claim one due instant per available company and return newly created cycle IDs."""
    if batch_size < 1:
        raise ValueError("Batch size must be positive.")
    now = clock()
    if timezone.is_naive(now):
        raise ValueError("The monitor clock must return an aware datetime.")
    now = now.astimezone(UTC)

    claimed_ids = []
    with transaction.atomic():
        companies = (
            Company.objects.select_for_update(skip_locked=True)
            .filter(monitor_active=True, monitor_next_due_at__lte=now)
            .order_by("monitor_next_due_at", "pk")[:batch_size]
        )
        for company in companies:
            due_at, following = _due_window(company, now)
            cycle, created = MonitorCycle.objects.get_or_create(company=company, due_at=due_at)
            if created:
                # The source IDs come from this same company. Eligibility is evaluated later.
                MonitorParticipation.objects.bulk_create(
                    MonitorParticipation(cycle=cycle, company_source_id=source_id)
                    for source_id in company.sources.values_list("pk", flat=True)
                )
                claimed_ids.append(cycle.pk)
            company.monitor_next_due_at = following
            company.save(update_fields=["monitor_next_due_at"])
    return claimed_ids


def start_pending_participations(*, batch_size=50, waiting_turn=0):
    """Try up to batch_size participations per status and return newly started run IDs."""
    if batch_size < 1:
        raise ValueError("Batch size must be positive.")
    using = settings.PROCRASTINATE_DATABASE_ALIAS
    started_ids = []
    with transaction.atomic(using=using):
        participations = (
            MonitorParticipation.objects.using(using)
            .select_related("company_source", "cycle__company")
            .filter(cycle__company__monitor_active=True, search_run__isnull=True)
        )
        waiting = participations.filter(status=MonitorParticipationStatus.WAITING).order_by("pk")
        waiting_count = waiting.count()
        if waiting_count:
            offset = (waiting_turn * batch_size) % waiting_count
            # Pick the start of this turn without locking the rows it passes.
            pivot = list(waiting.values_list("pk", flat=True)[offset:offset + 1])
            if pivot:
                waiting = waiting.order_by(Case(When(pk__lt=pivot[0], then=True), default=False), "pk")
        pending = participations.filter(status=MonitorParticipationStatus.PENDING).order_by(
            "cycle__due_at", "pk",
        )
        # Visit existing waits first so a newly waiting participant is tried only once.
        for batch in (waiting, pending):
            locked = batch.select_for_update(
                of=("self", "company_source", "cycle__company"), skip_locked=True, no_key=True,
            )[:batch_size]
            for participation in locked:
                run_id = _start_participation(participation, using=using)
                if run_id is not None:
                    started_ids.append(run_id)
    return started_ids


def _start_participation(participation, *, using):
    source = participation.company_source
    status = MonitorParticipationStatus.WAITING
    if not source.enabled:
        status = MonitorParticipationStatus.SKIPPED
        reason = "source_disabled"
    elif source.source != Source.GRAYHATWARFARE:
        reason = "connector_pending"
    else:
        try:
            run = start_search(source.pk, origin=SearchRunOrigin.SCHEDULED)
        except ValidationError as error:
            reason = getattr(error, "code", None)
            if reason == "source_disabled":
                status = MonitorParticipationStatus.SKIPPED
            elif reason not in _RETRYABLE_START_REASONS:
                raise
        else:
            participation.search_run = run
            participation.status = MonitorParticipationStatus.STARTED
            participation.reason_code = ""
            participation.save(using=using, update_fields=["search_run", "status", "reason_code"])
            return run.pk

    if (participation.status, participation.reason_code) != (status, reason):
        participation.status = status
        participation.reason_code = reason
        participation.save(using=using, update_fields=["status", "reason_code"])
    return None
