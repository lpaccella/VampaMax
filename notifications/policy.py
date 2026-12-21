"""Classify notification candidates without loading preferences or recording events."""

from dataclasses import dataclass
from enum import StrEnum

from analysis.schema import CONFIDENCES, PRIORITIES

from .models import AlertPolicy, BudgetPolicy, EventKind, InitialBatchPolicy, OperationalPolicy


class NotificationTrigger(StrEnum):
    INCREMENTAL = "incremental"
    ACCEPTED_INITIAL_BATCH = "accepted_initial_batch"
    UNCHANGED = "unchanged"
    PERMISSION_REQUEST = "permission_request"
    OPERATIONAL_ERROR = "operational_error"
    BUDGET_EXHAUSTED = "budget_exhausted"


@dataclass(frozen=True, kw_only=True)
class NotificationPolicy:
    """Explicit installation snapshot. Evaluate preferences.is_complete outside this module."""

    enabled: bool
    complete: bool
    alert_policy: str
    initial_batch_policy: str
    permission_policy: str
    error_policy: str
    budget_policy: str

    @property
    def approved(self):
        return (
            self.alert_policy == AlertPolicy.HIGH_OR_CRITICAL
            and self.initial_batch_policy == InitialBatchPolicy.SUMMARY_ONLY
            and self.permission_policy == OperationalPolicy.INBOX_ONLY
            and self.error_policy == OperationalPolicy.INBOX_ONLY
            and self.budget_policy == BudgetPolicy.ONCE_PER_EPISODE
        )


@dataclass(frozen=True, kw_only=True)
class NotificationDecision:
    reason: str
    immediate: EventKind | None = None
    include_in_summary: bool = False


def classify_notification(
    *,
    policy: NotificationPolicy | None,
    trigger: NotificationTrigger,
    created: bool,
    automatic: bool | None = None,
    priority: str | None = None,
    confidence: str | None = None,
) -> NotificationDecision:
    """Classify one occurrence, independently of transport and receipt state.

    Supply the actual job origin and Assessment.automatic separately. For
    assessments, created refers to a new result for the resource version.
    For budget exhaustion it refers to a new episode. The caller owns identity
    checks and transactional deduplication.
    """
    if policy is None or policy.complete is not True:
        return NotificationDecision(reason="incomplete_preferences")
    if policy.enabled is not True:
        return NotificationDecision(reason="disabled_preferences")
    if not policy.approved:
        return NotificationDecision(reason="unapproved_policy")

    if trigger == NotificationTrigger.PERMISSION_REQUEST:
        return NotificationDecision(reason="permission_inbox_only")
    if trigger == NotificationTrigger.OPERATIONAL_ERROR:
        return NotificationDecision(reason="error_inbox_only")
    if trigger == NotificationTrigger.UNCHANGED:
        return NotificationDecision(reason="unchanged_resource")
    if created is not True:
        return NotificationDecision(reason="repeat")
    if trigger == NotificationTrigger.BUDGET_EXHAUSTED:
        return NotificationDecision(reason="new_exhaustion_episode", immediate=EventKind.BUDGET)

    if trigger not in (NotificationTrigger.ACCEPTED_INITIAL_BATCH, NotificationTrigger.INCREMENTAL):
        return NotificationDecision(reason="unknown_origin")
    if automatic is False:
        return NotificationDecision(reason="manual_comparison")
    if automatic is not True or priority not in PRIORITIES or confidence not in CONFIDENCES:
        return NotificationDecision(reason="invalid_assessment")
    if trigger == NotificationTrigger.ACCEPTED_INITIAL_BATCH:
        return NotificationDecision(reason="initial_batch", include_in_summary=True)

    # D7-04 uses priority alone. Even a low-confidence alert remains a summary item.
    if priority in ("high", "critical"):
        return NotificationDecision(reason="high_or_critical", immediate=EventKind.ALERT, include_in_summary=True)
    return NotificationDecision(reason="low_or_medium", include_in_summary=True)
