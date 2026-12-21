"""Commit identifier-only notification jobs alongside their durable events."""

from datetime import timedelta
from functools import partial

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import DEFAULT_DB_ALIAS, transaction
from django.db.models import CharField, Exists, OuterRef, Q, Value
from django.db.models.functions import Cast, Concat, Now
from django.utils import timezone
from procrastinate.contrib.django.django_connector import DjangoConnector
from procrastinate.contrib.django.models import ProcrastinateJob, ProcrastinateWorker
from procrastinate.manager import JobManager
from procrastinate.tasks import configure_task

from .models import DeliveryStatus, NotificationEvent


_LOCK_PREFIX = "notifications.event:"
_last_cutoff = None


def sender_enabled():
    return settings.TELEGRAM_SENDER and settings.TELEGRAM_REAL_ENABLED


def enqueue_pending(preferences, **selection):
    """All producers hold the installation lock until event and job commit."""
    from .tasks import deliver_notification

    if not sender_enabled():
        return
    using = settings.PROCRASTINATE_DATABASE_ALIAS
    if using != DEFAULT_DB_ALIAS or not transaction.get_connection(using).in_atomic_block:
        raise ImproperlyConfigured("Notifications and their queue require one database transaction.")

    # A worker lost before claiming the event must not block a fresh dispatch.
    # Once an attempt exists, only delivery recovery may decide its outcome.
    live_workers = ProcrastinateWorker.objects.using(using).filter(
        last_heartbeat__gte=Now() - timedelta(seconds=settings.WORKER_STALLED_SECONDS),
    )
    active_jobs = ProcrastinateJob.objects.using(using).filter(
        Q(status="todo") | Q(status="doing", worker_id__in=live_workers.values("pk")),
        task_name=deliver_notification.name,
        queueing_lock=Concat(Value(_LOCK_PREFIX), Cast(OuterRef("pk"), CharField())),
    )
    # Delivery locks event before preferences. Never wait here in reverse order.
    pending = NotificationEvent.objects.using(using).select_for_update(
        of=("self",), skip_locked=True,
    ).filter(
        ~Exists(active_jobs), scope=preferences, recipient=preferences.confirmed_recipient,
        status=DeliveryStatus.PENDING, attempts__isnull=True, **selection,
    ).order_by("pk")
    manager = JobManager(DjangoConnector(alias=using))
    for event_id in pending.values_list("pk", flat=True).iterator():
        # Only the queueing lock is needed. The durable claim in deliver_event
        # serializes execution even if an old worker comes back to life.
        configure_task(
            name=deliver_notification.name, queue=deliver_notification.queue, job_manager=manager,
            queueing_lock=f"{_LOCK_PREFIX}{event_id}",
        ).defer(event_id=event_id)


def _remember_cutoff(schedule, day):
    global _last_cutoff
    if _last_cutoff is None or _last_cutoff[0] != schedule or day > _last_cutoff[1]:
        _last_cutoff = (schedule, day)


@transaction.atomic
def dispatch_notifications(*, clock=timezone.now):
    """Close overdue days in order, then sweep all missing deliveries in one pass."""
    from .digests import build_due_digests
    from .events import _lock_enabled_preferences

    preferences = _lock_enabled_preferences()
    if preferences is None:
        return
    schedule = (bytes(preferences.confirmed_recipient), preferences.time_zone, preferences.summary_time)
    previous = _last_cutoff
    closed = previous[1] if previous and previous[0] == schedule else None
    run = build_due_digests(clock=clock, closed_through=closed)
    if run.closed_through is None or not preferences.is_active:
        return
    enqueue_pending(preferences)
    # Nonempty summaries survive restarts. Empty days have no database row,
    # so another process can still assign a late commit to an empty cutoff.
    # Only this local hint waits for commit, never the queue insertion.
    transaction.on_commit(partial(_remember_cutoff, schedule, run.closed_through))
