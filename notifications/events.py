"""Persist notification candidates in the transaction that creates their source."""

from django.db import transaction

from analysis.models import BatchDecision

from .dispatch import enqueue_pending
from .models import EventKind, NotificationEvent, NotificationItem, NotificationPreferences
from .policy import NotificationPolicy, NotificationTrigger, classify_notification


def _lock_enabled_preferences():
    return NotificationPreferences.objects.select_for_update().filter(
        scope="installation", enabled=True,
    ).first()


def _policy(preferences):
    return NotificationPolicy(
        enabled=preferences.enabled, complete=preferences.is_complete,
        alert_policy=preferences.alert_policy, initial_batch_policy=preferences.initial_batch_policy,
        permission_policy=preferences.permission_policy, error_policy=preferences.error_policy,
        budget_policy=preferences.budget_policy,
    )


@transaction.atomic
def record_budget_exhaustion(*, exhaustion):
    """Record a newly opened episode inside the reservation transaction."""
    preferences = _lock_enabled_preferences()
    if preferences is None:
        return None
    decision = classify_notification(
        policy=_policy(preferences), trigger=NotificationTrigger.BUDGET_EXHAUSTED, created=True,
    )
    if decision.immediate != EventKind.BUDGET:
        return None
    event = NotificationEvent.record_budget(preferences=preferences, exhaustion=exhaustion)
    enqueue_pending(preferences, pk=event.pk)
    return event


@transaction.atomic
def record_assessment(*, assessment, attempt):
    """Record a newly created assessment inside the workflow's settlement transaction."""
    preferences = _lock_enabled_preferences()
    if preferences is None:
        return None

    # A newer version can arrive during evaluation. Use the job that actually ran.
    job = attempt.job
    target = job.target
    if (target.resource_id, target.observation_id) != (assessment.resource_id, assessment.observation_id):
        return None
    if job.member_id is not None:
        if not target.eligible or target.batch.status != BatchDecision.Action.ACCEPTED:
            return None
        trigger = NotificationTrigger.ACCEPTED_INITIAL_BATCH
    else:
        if not target.incremental or target.evidence_version != assessment.evidence_version:
            return None
        trigger = NotificationTrigger.INCREMENTAL

    decision = classify_notification(
        policy=_policy(preferences), trigger=trigger, created=True, automatic=assessment.automatic,
        priority=assessment.result["priority"], confidence=assessment.result["confidence"],
    )
    if not decision.include_in_summary:
        return None
    item = NotificationItem.record(
        preferences=preferences, assessment=assessment, batch_member=job.member,
        alert=decision.immediate == EventKind.ALERT,
    )
    if decision.immediate == EventKind.ALERT:
        enqueue_pending(preferences, item_id=item.pk)
    return item
