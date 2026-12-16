"""Classify storage observations using only indexed metadata."""

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum

from .connectors.contracts import NormalizedReference, StorageLocation


class ChangeKind(StrEnum):
    BASELINE = "baseline"
    NEW = "new"
    REPEAT = "repeat"
    RELEVANT_CHANGE = "relevant_change"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"


def _as_utc(value: datetime) -> datetime:
    if value.utcoffset() is None:
        raise ValueError("Observation timestamps must be timezone-aware.")
    return value.astimezone(UTC)


@dataclass(frozen=True, kw_only=True)
class ObservationSnapshot:
    company_source_id: int
    observed_at: datetime
    reference: NormalizedReference

    def __post_init__(self):
        storage = self.reference.storage
        if storage is None or not all((storage.storage_type, storage.bucket, storage.path)):
            raise ValueError("A storage observation requires a storage type, bucket and path.")
        dates = {}
        for field in ("published_at", "modified_at", "captured_at"):
            value = getattr(self.reference, field)
            if value is not None:
                dates[field] = _as_utc(value)
        object.__setattr__(self, "observed_at", _as_utc(self.observed_at))
        object.__setattr__(self, "reference", replace(self.reference, **dates))

    @property
    def identity(self) -> tuple[int, StorageLocation | None]:
        return self.company_source_id, self.reference.storage


@dataclass(frozen=True, kw_only=True)
class ChangeComparison:
    kind: ChangeKind
    previous: ObservationSnapshot | None
    current: ObservationSnapshot
    differing_fields: tuple[str, ...] = ()


def compare_observations(
    previous: ObservationSnapshot | None,
    current: ObservationSnapshot,
    *,
    baseline_established: bool,
) -> ChangeComparison:
    """Compare the same resource across observations.

    The caller supplies the prior observation for this resource, if any,
    and whether the inventory already has a baseline.
    """
    if previous is None:
        return ChangeComparison(
            kind=ChangeKind.NEW if baseline_established else ChangeKind.BASELINE,
            previous=None,
            current=current,
        )
    if previous.identity != current.identity:
        raise ValueError("Observations must refer to the same storage resource.")

    before = previous.reference
    after = current.reference
    differing_fields = tuple(
        field
        for field in (
            "size_bytes", "modified_at", "published_at", "captured_at", "name",
            "publisher", "attribution_evidence", "url", "provider_id", "provider_bucket_id",
        )
        if getattr(before, field) != getattr(after, field)
    )
    if (
        "size_bytes" in differing_fields
        and "modified_at" in differing_fields
        and None not in (before.size_bytes, after.size_bytes, before.modified_at, after.modified_at)
    ):
        kind = ChangeKind.RELEVANT_CHANGE
    elif differing_fields:
        kind = ChangeKind.INSUFFICIENT_EVIDENCE
    else:
        kind = ChangeKind.REPEAT
    return ChangeComparison(
        kind=kind, previous=previous, current=current, differing_fields=differing_fields
    )
