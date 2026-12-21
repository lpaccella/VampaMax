"""Claim and settle one notification. Dispatch and retry scheduling live elsewhere."""

import httpx
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from .config import load_sender_config
from .links import internal_id
from .messages import NotificationMessage
from .models import (
    DeliveryAttempt, DeliveryError, DeliveryResult, DeliveryStatus, NotificationEvent,
    NotificationPreferences,
)
from .recovery import delivery_session, finish_attempt
from .telegram import TelegramResult, send_message


@sensitive_variables()
@transaction.atomic(durable=True)
def _claim(event_id):
    event = NotificationEvent.objects.select_for_update().filter(
        pk=event_id, status__in=(DeliveryStatus.PENDING, DeliveryStatus.RETRY_WAIT),
    ).first()
    if event is None:
        return None

    previous = event.attempts.select_for_update().last()
    if event.status == DeliveryStatus.PENDING:
        if previous is not None:
            return None
        number = 1
    else:
        # Only an explicitly scheduled, due attempt can release the prior slot.
        if (previous is None or previous.next_retry_at is None
                or previous.next_retry_at > timezone.now()):
            return None
        number = previous.number + 1

    # Serialize with preference edits through the commit of the send marker.
    # Never substitute the installation's new destination for a frozen one.
    if not NotificationPreferences.objects.select_for_update().filter(
        pk=event.scope_id, enabled=True, confirmed_recipient=event.recipient,
    ).exists():
        return None
    config = load_sender_config(recipient=event.recipient)
    if config is None:
        return None

    message = NotificationMessage(event)
    attempt = DeliveryAttempt.objects.create(event=event, number=number, started_at=timezone.now())
    event.status = DeliveryStatus.SENDING
    event.save(update_fields=["status"])
    attempt.possible_send_at = timezone.now()
    attempt.save(update_fields=["possible_send_at"])
    return attempt.pk, config, message


@transaction.atomic(durable=True)
def _settle(event_id, attempt_id, outcome):
    # Use the same lock order as the claim. Another session may have closed
    # this attempt or even started a different one while the request was out.
    event = NotificationEvent.objects.select_for_update().get(pk=event_id)
    if event.status != DeliveryStatus.SENDING:
        return None
    attempt = event.attempts.select_for_update().last()
    if (attempt is None or attempt.pk != attempt_id or attempt.result != DeliveryResult.ACTIVE
            or attempt.finished_at is not None or attempt.possible_send_at is None):
        return None

    if not isinstance(outcome, TelegramResult) or (
        outcome.result == DeliveryResult.ACCEPTED
        and (type(outcome.message_id) is not int or not 0 < outcome.message_id < 2**63)
    ):
        outcome = TelegramResult(DeliveryResult.UNCERTAIN, DeliveryError.INVALID_RESPONSE)
    return finish_attempt(event, attempt, outcome)


@sensitive_variables()
def deliver_event(*, event_id: int, transport: httpx.BaseTransport) -> DeliveryStatus | None:
    """Return the committed status, or None if no outcome was applied.

    The worker supplies a dedicated transport without retries. Only the event
    identifier belongs in the queue. There is no default network transport.
    """
    if not transaction.get_autocommit():
        raise ValueError("Notification delivery requires an autocommit boundary.")
    if not isinstance(transport, httpx.BaseTransport):
        raise ValueError("An explicit notification transport is required.")

    with delivery_session(internal_id(event_id)):
        return _deliver(event_id, transport)


@sensitive_variables()
def _deliver(event_id, transport):
    claim = _claim(event_id)
    if claim is None:
        return None
    attempt_id, config, message = claim

    # Check committed state again after releasing the locks. A rollback, a
    # superseded claim or a changed recipient must not reach the transport.
    if not DeliveryAttempt.objects.filter(
        pk=attempt_id, event_id=event_id, result=DeliveryResult.ACTIVE,
        possible_send_at__isnull=False, event__status=DeliveryStatus.SENDING,
        event__scope__enabled=True, event__scope__confirmed_recipient=F("event__recipient"),
    ).exists():
        outcome = TelegramResult(DeliveryResult.UNCERTAIN, DeliveryError.INTERRUPTED)
    else:
        outcome = None
        try:
            with httpx.Client(transport=transport, trust_env=False, follow_redirects=False) as client:
                outcome = send_message(config=config, message=message, client=client)
        except Exception:
            # Never propagate private exception details. A failure during
            # client cleanup must not discard an already received outcome.
            if outcome is None:
                outcome = TelegramResult(DeliveryResult.UNCERTAIN, DeliveryError.TRANSPORT_ERROR)
    return _settle(event_id, attempt_id, outcome)
