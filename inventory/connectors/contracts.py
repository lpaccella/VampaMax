"""Data exchanged when an inventory connector reads one page."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


type PagePosition = int | str


class PageCoverage(StrEnum):
    PARTIAL = "partial"
    COMPLETE = "complete"
    EMPTY = "empty"
    RESTRICTED = "restricted"
    FAILED = "failed"


class PageReasonCode(StrEnum):
    PLAN_LIMIT = "plan_limit"
    FILTER_RESTRICTION = "filter_restriction"
    QUOTA_EXHAUSTED = "quota_exhausted"
    ACCESS_DENIED = "access_denied"
    RATE_LIMITED = "rate_limited"
    TRANSIENT_ERROR = "transient_error"
    INVALID_RESPONSE = "invalid_response"
    UNKNOWN = "unknown"


@dataclass(frozen=True, kw_only=True)
class PageRequest:
    source_id: str
    effective_query: str
    position: PagePosition | None


@dataclass(frozen=True, kw_only=True)
class StorageLocation:
    storage_type: str
    bucket: str
    path: str


@dataclass(frozen=True, kw_only=True)
class NormalizedReference:
    name: str
    url: str | None = None
    storage: StorageLocation | None = None
    provider_id: str | None = None
    provider_bucket_id: str | None = None
    size_bytes: int | None = None
    published_at: datetime | None = None
    modified_at: datetime | None = None
    captured_at: datetime | None = None
    publisher: str | None = None
    attribution_evidence: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class PageReason:
    code: PageReasonCode
    detail: str
    http_status: int | None = None
    retry_after_seconds: int | None = None


@dataclass(frozen=True, kw_only=True)
class PageResult:
    request: PageRequest
    coverage: PageCoverage
    references: tuple[NormalizedReference, ...] = ()
    next_position: PagePosition | None = None
    reason: PageReason | None = None

    def __post_init__(self):
        blocked = self.coverage in (PageCoverage.RESTRICTED, PageCoverage.FAILED)
        if blocked != (self.reason is not None):
            raise ValueError("Only restricted or failed pages must have a reason.")

        if self.coverage == PageCoverage.PARTIAL:
            position = self.request.position
            if self.next_position in (None, "", position):
                raise ValueError("Partial pages require an advancing next position.")
            if isinstance(position, int) and isinstance(self.next_position, int):
                if self.next_position < position:
                    raise ValueError("The next offset must be greater than the received offset.")
        elif self.next_position is not None:
            raise ValueError("Only partial pages can provide a next position.")

        if self.coverage == PageCoverage.COMPLETE and not self.references:
            raise ValueError("Complete pages must contain references. Use empty for a valid empty page.")
        if self.coverage in (PageCoverage.EMPTY, PageCoverage.FAILED) and self.references:
            raise ValueError("Empty or failed pages cannot contain references.")
