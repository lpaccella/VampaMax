"""Frozen source-scoped proposals and atomic dispatch; no spending here."""

from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal
import re
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from analysis.estimates import BatchEstimate, estimate_batch
from analysis.models import BatchDecision, BatchInvalidationReason, BatchMember, InitialBatch
from analysis.pricing import utc_instant
from companies.models import CompanySource
from inventory.models import Observation


class BatchConflict(ValueError):
    """A stale proposal, changed identity or conflicting decision needs review."""


@dataclass(frozen=True)
class BatchConditions:
    # Version identifiers, not prompts, schemas or input-policy documents.
    prompt_version: str
    schema_version: str
    input_policy_version: str

    def __post_init__(self):
        for value in (self.prompt_version, self.schema_version, self.input_policy_version):
            if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", value):
                raise ValueError("A short condition version identifier is required.")


@dataclass(frozen=True)
class DecisionResult:
    decision: BatchDecision
    created: bool


def _json_value(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return utc_instant(value).isoformat()
    if isinstance(value, dict):
        return {key: _json_value(entry) for key, entry in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_value(entry) for entry in value]
    return value


def _snapshot(estimate, conditions):
    if type(estimate) is not BatchEstimate or type(conditions) is not BatchConditions:
        raise ValueError("A batch estimate and versioned conditions are required.")
    # Recompute totals from the supplied dated rates and assumptions. This does
    # not verify provider prices; those still require the owner's live-use review.
    rates = tuple(dict.fromkeys(rate for entry in estimate.eligible for rate in entry.rates))
    items = tuple(entry.item for entry in estimate.eligible) + estimate.pending
    rebuilt = estimate_batch(company_id=estimate.company_id, model=estimate.model,
                             items=items, rates=rates, at=estimate.priced_at)
    if rebuilt != estimate:
        raise BatchConflict("The estimate does not reproduce from its frozen assumptions.")
    snapshot = _json_value(asdict(estimate))
    snapshot["format_version"] = 1
    snapshot["pricing_complete"] = estimate.pricing_complete
    return snapshot, asdict(conditions), items


def _locked_source(company_source_id, company_id):
    return CompanySource.objects.select_for_update().get(pk=company_source_id, company_id=company_id)


def _latest(source):
    return InitialBatch.objects.filter(company_source=source).order_by("-version").first()


def request_batch(*, company_source_id, estimate, conditions, request_id, previous_id=None):
    """Persist exactly the shown estimate; renewals always require a new decision.

    A new source starts its own history even if another source was accepted.
    Repeat the request UUID only for delivery retries of identical terms. After
    rejection or invalidation, supply the latest version as previous_id and a new
    UUID. Pending or accepted proposals must be explicitly invalidated to change.
    """
    request_id = UUID(str(request_id))
    snapshot, condition_snapshot, items = _snapshot(estimate, conditions)
    now = utc_instant(timezone.now())
    with transaction.atomic():
        source = _locked_source(company_source_id, estimate.company_id)
        existing = InitialBatch.objects.filter(company_source=source, request_id=request_id).first()
        if existing is not None:
            if (existing.estimate != snapshot or existing.conditions != condition_snapshot
                    or existing.previous_id != previous_id):
                raise BatchConflict("The request identity has different frozen terms.")
            return existing
        previous = _latest(source)
        if previous is None:
            if previous_id is not None:
                raise BatchConflict("The source has no previous proposal.")
        elif previous.pk != previous_id or previous.status not in ("rejected", "invalidated"):
            raise BatchConflict("Renew the latest rejected or invalidated proposal explicitly.")

        observations = Observation.objects.filter(
            pk__in=[item.observation_id for item in items],
        ).values_list("pk", "resource_id", "resource__company_source_id", "search_run_query__search_run__company_source_id")
        linked = {pk: (resource, resource_source, query_source)
                  for pk, resource, resource_source, query_source in observations}
        if any(linked.get(item.observation_id) != (item.resource_id, source.pk, source.pk) for item in items):
            raise BatchConflict("Every member and observation must belong to this company source.")

        batch = InitialBatch.objects.create(
            company_source=source, version=1 if previous is None else previous.version + 1,
            previous=previous, request_id=request_id, estimate=snapshot,
            conditions=condition_snapshot, requested_at=now,
        )
        BatchMember.objects.bulk_create([
            BatchMember(batch=batch, resource_id=item.resource_id, observation_id=item.observation_id,
                        position=index, eligible=item.pending_reason is None,
                        pending_reason=item.pending_reason or "")
            for index, item in enumerate(items)
        ])
        return batch


def _batch_and_source(batch_id, company_id):
    # Discover the source without locking in the opposite order to request_batch.
    source_id = InitialBatch.objects.filter(
        pk=batch_id, company_source__company_id=company_id,
    ).values_list("company_source_id", flat=True).get()
    source = _locked_source(source_id, company_id)
    return InitialBatch.objects.select_for_update().get(pk=batch_id), source


def decide_batch(*, batch_id, company_id, action):
    """One decision for one exact displayed version, including delivery retries."""
    from .dispatch import dispatch_accepted_batch, require_shared_database

    require_shared_database()
    action = BatchDecision.Action(action)
    with transaction.atomic():
        batch, source = _batch_and_source(batch_id, company_id)
        if batch.invalidated_at is not None or _latest(source).pk != batch.pk:
            raise BatchConflict("This estimate is invalidated or superseded; request a new decision.")
        existing = BatchDecision.objects.filter(batch=batch).first()
        if existing is not None:
            if existing.action != action:
                raise BatchConflict("This version already has a different decision.")
            if action == BatchDecision.Action.ACCEPTED:
                dispatch_accepted_batch(batch_id=batch.pk, company_id=company_id)
            return DecisionResult(existing, False)
        if action == BatchDecision.Action.ACCEPTED and not batch.estimate["pricing_complete"]:
            raise BatchConflict("An empty or incompletely priced batch cannot be accepted.")
        decision = BatchDecision.objects.create(batch=batch, action=action)
        if action == BatchDecision.Action.ACCEPTED:
            dispatch_accepted_batch(batch_id=batch.pk, company_id=company_id)
        return DecisionResult(decision, True)


def invalidate_batch(*, batch_id, company_id, reason):
    """Revoke use of a proposal without erasing its original terms or decision."""
    reason = BatchInvalidationReason(reason)
    with transaction.atomic():
        batch, source = _batch_and_source(batch_id, company_id)
        if batch.invalidated_at is not None:
            return batch
        if _latest(source).pk != batch.pk:
            raise BatchConflict("Only the latest proposal can be invalidated.")
        batch.invalidated_at = utc_instant(timezone.now())
        batch.invalidation_reason = reason
        batch.save(update_fields=["invalidated_at", "invalidation_reason"])
        return batch
