"""Decide when a blocked inventory read can be attempted again."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from companies.models import Source

from .connectors.contracts import PageReason, PageReasonCode
from .models import SearchRunStatus


_INITIAL_BACKOFF_SECONDS = 30
_MAX_BACKOFF_SECONDS = 300
_MAX_RETRIES = 5
_RETRYABLE = (PageReasonCode.TRANSIENT_ERROR, PageReasonCode.RATE_LIMITED)
_PAUSE = (
    PageReasonCode.QUOTA_EXHAUSTED,
    PageReasonCode.ACCESS_DENIED,
    PageReasonCode.PLAN_LIMIT,
    PageReasonCode.FILTER_RESTRICTION,
)


@dataclass(frozen=True, kw_only=True)
class RetryDecision:
    status: SearchRunStatus
    detail: str
    next_retry_at: datetime | None = None


def decide_retry(
    reason: PageReason, *, source_id: str, failed_attempts: int, now: datetime
) -> RetryDecision:
    """Classify a blocked response using the count including the current failure."""
    detail = reason.detail
    if reason.code in _PAUSE:
        return RetryDecision(status=SearchRunStatus.PAUSED, detail=detail)

    if reason.code == PageReasonCode.UNKNOWN:
        detail = f"{detail} The cause could not be classified for automatic retry."

    if reason.code in _RETRYABLE:
        if (
            reason.code == PageReasonCode.RATE_LIMITED
            and reason.http_status == 429
            and source_id == Source.GRAYHATWARFARE
        ):
            detail = f"{detail} This response does not establish whether the account quota is exhausted."

        if failed_attempts > _MAX_RETRIES:
            detail = f"{detail} The automatic retry limit for this position was reached."
        else:
            backoff = min(_INITIAL_BACKOFF_SECONDS * 2 ** (failed_attempts - 1), _MAX_BACKOFF_SECONDS)
            delay = max(backoff, reason.retry_after_seconds or 0)
            try:
                next_retry_at = now + timedelta(seconds=delay)
            except OverflowError:
                detail = f"{detail} The provider's retry time is outside the supported date range."
            else:
                return RetryDecision(
                    status=SearchRunStatus.WAITING_RETRY,
                    detail=detail,
                    next_retry_at=next_retry_at,
                )

    return RetryDecision(status=SearchRunStatus.FAILED, detail=detail)
