"""Close local daily cutoffs using the installation's recorded notification items."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import cache
from zoneinfo import ZoneInfo

from django.db import transaction
from django.db.models import Count, F, OuterRef, Q, Subquery
from django.utils import timezone

from analysis.models import BatchDecision, InitialBatch
from analysis.pricing import utc_instant
from analysis.schema import PRIORITIES

from .events import _lock_enabled_preferences, _policy
from .models import (
    DeliveryAttempt, DeliveryResult, DeliveryStatus, EventKind, NotificationEvent, NotificationItem,
    SummaryMember,
)


DAY = timedelta(days=1)


@dataclass(frozen=True)
class InitialBatchBlock:
    company_id: int
    batch_id: int
    item_ids: tuple[int, ...]
    pending_count: int


@dataclass(frozen=True)
class Digest:
    event: NotificationEvent
    initial_blocks: tuple[InitialBatchBlock, ...]


@dataclass(frozen=True)
class DigestRun:
    digests: tuple[Digest, ...]
    closed_through: date | None


def daily_cutoff(local_date: date, summary_time: time, time_zone: str) -> datetime:
    """Return the first occurrence, or the exact end of a gap, in UTC (D7-06)."""
    if type(local_date) is not date or not isinstance(summary_time, time) or summary_time.tzinfo is not None:
        raise ValueError("A local date and a time without an offset are required.")
    zone = ZoneInfo(time_zone)
    target = datetime.combine(local_date, summary_time)
    first = target.replace(tzinfo=zone, fold=0).astimezone(UTC)
    if first.astimezone(zone).replace(tzinfo=None) == target:
        return first

    # The two folds of a nonexistent time straddle the transition. Find the
    # first valid wall time after the gap, even for non-hour offset changes.
    before = target.replace(tzinfo=zone, fold=1).astimezone(UTC)
    after = first
    while after - before > timedelta.resolution:
        middle = before + (after - before) // 2
        if middle.astimezone(zone).replace(tzinfo=None) < target:
            before = middle
        else:
            after = middle
    return after


def initial_batch_blocks(summary):
    """Rebuild the first block from frozen membership, even after later results."""
    groups = {}
    rows = summary.members.filter(item__batch_member__isnull=False).values_list(
        "item__company_id", "item__batch_member__batch_id", "item_id",
    )
    for company_id, batch_id, item_id in rows:
        groups.setdefault((company_id, batch_id), []).append(item_id)
    if not groups:
        return ()

    earlier = SummaryMember.objects.filter(
        summary__scope_id=summary.scope_id, summary__recipient=summary.recipient,
        summary__local_date__lt=summary.local_date, item__batch_member__isnull=False,
    ).order_by().values("item__batch_member__batch_id")
    # Batch membership is frozen at estimation. Count every member still
    # awaiting a result at this first cutoff, including permission waits.
    batches = InitialBatch.objects.filter(pk__in=[batch_id for _, batch_id in groups]).exclude(pk__in=earlier)
    totals = dict(batches.annotate(total=Count("members")).values_list("pk", "total"))
    return tuple(
        InitialBatchBlock(company_id, batch_id, tuple(ids), totals[batch_id] - len(ids))
        for (company_id, batch_id), ids in groups.items() if batch_id in totals
    )


def _candidates(preferences, through):
    # Read each item and its receipt in a single PostgreSQL snapshot. A sent
    # status alone is insufficient, as is an uncertain attempt closed by hand.
    receipt = DeliveryAttempt.objects.filter(
        event__item_id=OuterRef("pk"), event__kind=EventKind.ALERT,
        event__recipient=preferences.confirmed_recipient, event__scope=preferences,
        event__status=DeliveryStatus.SENT, result=DeliveryResult.ACCEPTED, message_id__gt=0,
    ).order_by().values("finished_at")[:1]
    return NotificationItem.objects.filter(
        recipient=preferences.confirmed_recipient, summary_member__isnull=True,
        assessment__automatic=True, assessment__assessed_at__lte=through,
    ).filter(
        Q(batch_member__isnull=True) |
        Q(batch_member__eligible=True, batch_member__batch__decision__action=BatchDecision.Action.ACCEPTED)
    ).only("pk", "company_id").annotate(
        assessed_at=F("assessment__assessed_at"), priority=F("assessment__result__priority"),
        received_at=Subquery(receipt),
    ).order_by("assessed_at", "pk")


@transaction.atomic
def build_due_digests(*, clock=timezone.now, closed_through=None):
    """Materialize new summaries in local date order and return their frozen blocks.

    Existing summaries close all earlier dates for this recipient. A scheduler
    can pass back the last closed local date for the same recipient and schedule
    to carry progress across empty days, which have no notification row.
    """
    preferences = _lock_enabled_preferences()
    policy = _policy(preferences) if preferences is not None else None
    if policy is None or not policy.complete or not policy.approved:
        return DigestRun((), closed_through)

    zone = ZoneInfo(preferences.time_zone)
    now = utc_instant(clock())

    @cache
    def cutoff(day):
        return daily_cutoff(day, preferences.summary_time, preferences.time_zone)

    last_due = now.astimezone(zone).date()
    if cutoff(last_due) > now:
        last_due -= DAY
    previous = NotificationEvent.objects.filter(
        kind=EventKind.SUMMARY, scope=preferences, recipient=preferences.confirmed_recipient,
    ).order_by("-local_date").values_list("local_date", flat=True).first()
    if previous is not None and (closed_through is None or previous > closed_through):
        closed_through = previous
    if closed_through is not None and closed_through >= last_due:
        return DigestRun((), closed_through)

    # Jump over empty dates. An older assessment committed after its original
    # summary was sealed belongs to the earliest still-open cutoff.
    groups = {}
    for item in _candidates(preferences, cutoff(last_due)).iterator():
        day = item.assessed_at.astimezone(zone).date()
        if closed_through is not None and day <= closed_through:
            day = closed_through + DAY
        while day <= last_due and (
            item.assessed_at > cutoff(day) or cutoff(day).astimezone(zone).date() != day
        ):
            day += DAY
        if day <= last_due:
            groups.setdefault(day, []).append(item)

    digests = []
    for day, items in sorted(groups.items()):
        # Stable ties retain assessment time and item ID order.
        items.sort(key=lambda item: (item.company_id, -PRIORITIES.index(item.priority)))
        at = cutoff(day)
        confirmed = [item.pk for item in items if item.received_at is not None and item.received_at <= at]
        event = NotificationEvent.record_summary(
            preferences=preferences, local_date=day, cutoff_at=at,
            items=items, confirmed_item_ids=confirmed,
        )
        digests.append(Digest(event, initial_batch_blocks(event)))
    return DigestRun(tuple(digests), last_due)
