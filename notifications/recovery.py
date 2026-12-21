"""Recover notification work from committed evidence, never from a missing receipt."""

from contextlib import contextmanager
from datetime import timedelta

from asgiref.sync import async_to_sync
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.db import DEFAULT_DB_ALIAS, connection, transaction
from django.db.models import CharField, Exists, F, OuterRef, Q, Value
from django.db.models.functions import Cast, Concat, Now
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables
from procrastinate.contrib.django.django_connector import DjangoConnector
from procrastinate.contrib.django.models import ProcrastinateJob, ProcrastinateWorker
from procrastinate.jobs import Status
from procrastinate.manager import JobManager
from procrastinate.tasks import configure_task

from .dispatch import _LOCK_PREFIX, sender_enabled
from .links import internal_id
from .models import (
    DeliveryError, DeliveryResolution, DeliveryResult, DeliveryStatus, NotificationEvent,
    NotificationPreferences,
)
from .telegram import TelegramResult


# D7-11 includes the initial attempt. Use the same exponential delay as inventory.
_MAX_ATTEMPTS = 3
_INITIAL_BACKOFF_SECONDS = 30
_RETRYABLE = {
    (DeliveryResult.NOT_SENT, DeliveryError.TIMEOUT_BEFORE_SEND),
    (DeliveryResult.NOT_SENT, DeliveryError.CONNECTION_FAILED),
    (DeliveryResult.REJECTED, DeliveryError.RATE_LIMITED),
}


def _require_shared_database():
    if settings.PROCRASTINATE_DATABASE_ALIAS != DEFAULT_DB_ALIAS:
        raise ImproperlyConfigured("Notifications and their queue require one database transaction.")


@contextmanager
def delivery_session(event_id):
    """Exclude recovery through HTTP and settlement without holding a transaction.

    Concurrent senders still arbitrate the claim under the event row lock. Only
    recovery needs exclusive access, even if the worker heartbeat has expired.
    """
    _require_shared_database()
    key = f"{_LOCK_PREFIX}{event_id}"
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_lock_shared(hashtextextended(%s, 0))", [key])
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock_shared(hashtextextended(%s, 0))", [key])


def _retry_at(attempt, retry_after):
    if attempt.number >= _MAX_ATTEMPTS:
        return None
    failure = (attempt.result, attempt.error_code)
    interrupted_before_send = (
        failure == (DeliveryResult.NOT_SENT, DeliveryError.INTERRUPTED) and attempt.possible_send_at is None
    )
    if not interrupted_before_send and failure not in _RETRYABLE:
        return None
    delay = _INITIAL_BACKOFF_SECONDS * 2 ** (attempt.number - 1)
    try:
        return attempt.finished_at + timedelta(seconds=max(delay, retry_after or 0))
    except OverflowError:
        # Never shorten a provider delay outside the supported date range.
        return None


def _delivery_jobs():
    from .tasks import deliver_notification

    return ProcrastinateJob.objects.filter(
        task_name=deliver_notification.name, queue_name=deliver_notification.queue,
    )


def _enqueue_retry(event, attempt):
    """The event lock serializes both settlement and repair of a missing queue row."""
    from .tasks import deliver_notification

    if not sender_enabled() or attempt.next_retry_at is None:
        return
    key = f"{_LOCK_PREFIX}{event.pk}"
    if _delivery_jobs().filter(queueing_lock=key, status="todo").exists():
        return
    if not NotificationPreferences.objects.filter(
        pk=event.scope_id, enabled=True, confirmed_recipient=event.recipient,
    ).exists():
        return
    configure_task(
        name=deliver_notification.name, queue=deliver_notification.queue, queueing_lock=key,
        job_manager=JobManager(DjangoConnector(alias=DEFAULT_DB_ALIAS)),
        schedule_at=attempt.next_retry_at,
    ).defer(event_id=event.pk)


def finish_attempt(event, attempt, outcome):
    """Persist the result and any successor under the caller's event and attempt locks."""
    attempt.result = outcome.result
    attempt.error_code = outcome.error_code
    attempt.finished_at = timezone.now()
    attempt.next_retry_at = _retry_at(attempt, outcome.retry_after_seconds)
    if outcome.result == DeliveryResult.ACCEPTED:
        event.status = DeliveryStatus.SENT
        attempt.message_id = outcome.message_id
    elif outcome.result == DeliveryResult.UNCERTAIN:
        event.status = DeliveryStatus.UNCERTAIN
    elif attempt.next_retry_at is not None:
        event.status = DeliveryStatus.RETRY_WAIT
    else:
        event.status = DeliveryStatus.FAILED
    attempt.save(update_fields=["result", "error_code", "message_id", "finished_at", "next_retry_at"])
    event.save(update_fields=["status"])
    if event.status == DeliveryStatus.RETRY_WAIT:
        _enqueue_retry(event, attempt)
    return event.status


def _abandoned_jobs(event_id, timeout):
    """Return None if any execution is live or cannot be checked under lock."""
    doing = _delivery_jobs().filter(status="doing", args={"event_id": event_id})
    ids = list(doing.values_list("pk", flat=True))
    jobs = list(doing.select_for_update(skip_locked=True).filter(pk__in=ids))
    if len(jobs) != len(ids):
        return None
    for job in jobs:
        if job.worker_id is not None and not ProcrastinateWorker.objects.select_for_update(
            skip_locked=True,
        ).filter(pk=job.worker_id, last_heartbeat__lt=Now() - timeout).exists():
            return None
    return jobs


@transaction.atomic
def _recover_event(event_id, timeout):
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))",
                       [f"{_LOCK_PREFIX}{event_id}"])
        if not cursor.fetchone()[0]:
            return
    event = NotificationEvent.objects.select_for_update(skip_locked=True).filter(pk=event_id).first()
    if event is None:
        return
    jobs = _abandoned_jobs(event_id, timeout)
    if jobs is None:
        return

    if event.status == DeliveryStatus.SENDING:
        attempt = event.attempts.select_for_update(skip_locked=True).filter(result=DeliveryResult.ACTIVE).first()
        if attempt is None:
            return
        result = DeliveryResult.NOT_SENT if attempt.possible_send_at is None else DeliveryResult.UNCERTAIN
        finish_attempt(event, attempt, TelegramResult(result, DeliveryError.INTERRUPTED))
    elif event.status == DeliveryStatus.RETRY_WAIT:
        attempt = event.attempts.last()
        if attempt is not None:
            _enqueue_retry(event, attempt)

    # Finish stale queue rows without invoking Procrastinate's generic retry.
    # The existing dispatch sweep handles PENDING events that were never claimed.
    manager = JobManager(DjangoConnector(alias=DEFAULT_DB_ALIAS))
    for job in jobs:
        status = Status.SUCCEEDED if event.status == DeliveryStatus.SENT else Status.FAILED
        async_to_sync(manager.finish_job_by_id_async)(job_id=job.pk, status=status, delete_job=False)


def recover_deliveries():
    """Run on startup and each notification tick, including after a worker was pruned."""
    _require_shared_database()
    timeout = timedelta(seconds=settings.WORKER_STALLED_SECONDS)
    live = ProcrastinateWorker.objects.filter(last_heartbeat__gte=Now() - timeout)
    stalled = _delivery_jobs().filter(status="doing").exclude(worker_id__in=live.values("pk"))
    # A task exception can also leave an active marker with no doing job.
    needs_check = Q(status=DeliveryStatus.SENDING)
    if sender_enabled():
        queued = _delivery_jobs().filter(
            status="todo", queueing_lock=Concat(Value(_LOCK_PREFIX), Cast(OuterRef("pk"), CharField())),
        )
        needs_check |= Q(
            ~Exists(queued), status=DeliveryStatus.RETRY_WAIT,
            scope__enabled=True, recipient=F("scope__confirmed_recipient"),
        )
    candidates = set(NotificationEvent.objects.filter(needs_check).values_list("pk", flat=True))
    for args in stalled.values_list("args", flat=True):
        if isinstance(args, dict) and set(args) == {"event_id"}:
            event_id = args["event_id"]
            if type(event_id) is int and 0 < event_id < 2**63:
                candidates.add(event_id)
    for event_id in sorted(candidates):
        _recover_event(event_id, timeout)


class ResolutionConflict(ValueError):
    """The displayed attempt is no longer open for review."""


@sensitive_variables()
@transaction.atomic
def resolve_uncertain(*, reviewer, event_id, attempt_id, reason, verification):
    """Close the displayed review once. Never alter provider evidence or enqueue work."""
    user_model = get_user_model()
    if (not isinstance(reviewer, user_model) or not reviewer.is_authenticated
            or not reviewer.is_active or reviewer._state.adding):
        raise PermissionDenied("An active authenticated owner is required.")
    event = NotificationEvent.objects.select_for_update().get(pk=internal_id(event_id))
    attempt = event.attempts.select_for_update().last()
    try:
        owner = user_model.objects.select_for_update().only("pk", "is_active").get()
    except (user_model.DoesNotExist, user_model.MultipleObjectsReturned):
        raise PermissionDenied("A unique installation owner is required.") from None
    if not owner.is_active or owner.pk != reviewer.pk:
        raise PermissionDenied("An active authenticated owner is required.")
    if (event.status != DeliveryStatus.UNCERTAIN or attempt is None
            or attempt.pk != internal_id(attempt_id) or attempt.result != DeliveryResult.UNCERTAIN
            or DeliveryResolution.objects.filter(attempt=attempt).exists()):
        raise ResolutionConflict("Reload the delivery history before deciding.")
    return DeliveryResolution.objects.create(
        attempt=attempt, reviewer=owner, reviewed_at=timezone.now(), reason=reason, verification=verification,
    )
