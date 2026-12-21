"""Append human decisions to the exact assessment shown to the owner."""

import re
import unicodedata

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from analysis.models import Assessment, AssessmentReview, ReviewState


_DECISIONS = (ReviewState.CONFIRMED, ReviewState.FALSE_POSITIVE, ReviewState.DISMISSED)
_TRANSITIONS = {
    ReviewState.PENDING: (ReviewState.IN_REVIEW, *_DECISIONS),
    ReviewState.IN_REVIEW: _DECISIONS,
    ReviewState.CONFIRMED: (ReviewState.RESOLVED, ReviewState.IN_REVIEW),
    ReviewState.FALSE_POSITIVE: (ReviewState.IN_REVIEW,),
    ReviewState.DISMISSED: (ReviewState.IN_REVIEW,),
    ReviewState.RESOLVED: (ReviewState.IN_REVIEW,),
}

# Reject recognizable credentials without rewriting the owner's statement.
# As in analysis.evidence, pattern checks cannot replace human redaction.
_SECRET = re.compile(
    r"-----BEGIN [^-]*PRIVATE KEY|\bbearer\s+\S+|://[^\s/]+:[^\s/]+@"
    r"|(?:password|passwd|passcode|secret|credential|api[_ -]?key|token|authorization|connection[_ -]?string)"
    r"['\"]?\s*(?:[:=]|\bis\b|\bare\b)"
    r"|\b(?:sk-[\w-]{10,}|gh[pousr]_\w{15,}|AKIA[A-Z0-9]{16}|eyJ[\w-]+\.[\w-]+\.[\w-]+)"
    r"|\b[A-Za-z0-9_+/=-]{32,}\b",
    re.IGNORECASE,
)


class ReviewConflict(ValueError):
    """The owner must reload the assessment before deciding again."""


@sensitive_variables()
def _validate_reason(reason, state):
    if not isinstance(reason, str) or not reason.strip():
        if state == ReviewState.RESOLVED:
            raise ValidationError({"reason": "Describe the evidence that confirms resolution."})
        raise ValidationError({"reason": "Provide a redacted reason for this decision."})
    limit = AssessmentReview._meta.get_field("reason").max_length
    if len(reason) > limit:
        raise ValidationError({"reason": f"Use at most {limit} characters."})
    normalized = unicodedata.normalize("NFKC", reason)
    if (any(unicodedata.category(char).startswith("C") and char not in "\r\n\t" for char in normalized)
            or _SECRET.search(normalized)):
        raise ValidationError({"reason": "Remove sensitive or invalid text from the reason."})


@sensitive_variables()
@transaction.atomic
def record_review(*, reviewer, company_id, resource_id, assessment_id, state, reason, expected_review_id):
    """Use the authenticated request user and the displayed review ID (None if pending).

    For resolution the reason is the owner's account of the verified remediation
    evidence. Never infer resolution from missing inventory observations.
    """
    user_model = get_user_model()
    if (not isinstance(reviewer, user_model) or not reviewer.is_authenticated
            or not reviewer.is_active or reviewer._state.adding):
        raise PermissionDenied("An active authenticated owner is required.")
    ids = (company_id, resource_id, assessment_id)
    if expected_review_id is not None:
        ids += (expected_review_id,)
    if any(type(value) is not int or value < 1 for value in ids):
        raise ValidationError("Supply exact assessment and review identifiers.")

    assessment = Assessment.objects.select_for_update(of=("self",)).only("pk").get(
        pk=assessment_id, resource_id=resource_id, resource__company_source__company_id=company_id,
        observation__resource_id=resource_id, provenance__observation_id=F("observation_id"),
        observation__search_run_query__search_run__company_source_id=F("resource__company_source_id"),
        observation__search_run_query__company_query__company_source_id=F("resource__company_source_id"),
    )
    # bootstrap_owner creates one ordinary account. Recheck it after any lock wait.
    try:
        owner = user_model.objects.only("pk", "is_active").get()
    except (user_model.DoesNotExist, user_model.MultipleObjectsReturned):
        raise PermissionDenied("A unique installation owner is required.") from None
    if not owner.is_active or owner.pk != reviewer.pk:
        raise PermissionDenied("An active authenticated owner is required.")

    # Read in a separate statement after acquiring the lock, including when
    # two first decisions race and there is no review row to lock yet.
    latest = assessment.reviews.only("state", "reviewed_at").order_by("-reviewed_at", "-pk").first()
    if expected_review_id != (latest.pk if latest else None):
        raise ReviewConflict("This review has changed. Reload the assessment before deciding.")
    current = latest.state if latest else ReviewState.PENDING
    if state not in _TRANSITIONS[current]:
        raise ValidationError({"state": "Choose a permitted review transition."})
    _validate_reason(reason, state)
    now = timezone.now()
    if latest and now < latest.reviewed_at:
        raise ReviewConflict("A new decision cannot predate the latest review.")
    return AssessmentReview.objects.create(
        assessment=assessment, reviewer=owner, state=state, reason=reason, reviewed_at=now,
    )
