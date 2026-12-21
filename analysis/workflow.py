"""Worker execution with committed reservations and transient evidence only.

ANALYSIS_EXECUTION_CONTEXT is an optional trusted callable (attempt_id=...). It
builds a short-lived ExecutionContext; no default credentials, remote transport,
permission or tokenizer exists. Like INVENTORY_PAGE_READER, this is an injection
boundary, never a queue argument. Live account/model/data approval remains off.
"""

from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP, localcontext
import json

from asgiref.sync import async_to_sync, sync_to_async
from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables
import httpx

from notifications.events import record_assessment

from . import budget, evidence, provider
from .batches import BatchConditions, _batch_and_source, _json_value, _snapshot
from .dispatch import _accepted, hold_delivery, require_shared_database
from .estimates import EstimateItem, QuantityRange, TokenEstimate, Workload, estimate_batch
from .models import (AnalysisAttempt, Assessment, BudgetPeriod, IncrementalVersion, LedgerAttempt, LedgerMovement,
                     MonthlyBudget, MovementKind)
from .periods import open_period
from .pricing import OCRUsage, PriceConcept, Rate, price_ocr_usage
from .prompts import PROMPT_VERSION
from .schema import ASSESSMENT_SCHEMA_VERSION, validate_coverage, validate_version_identifier


@dataclass(frozen=True)
class ExecutionContext:
    permit: evidence.EvidencePermit = field(repr=False)
    redaction: evidence.RedactionPlan = field(repr=False)
    evidence_version: str
    current_version: object = field(repr=False)
    # The configured model tokenizer must count the complete serialized request,
    # including instructions, schema and framing. No byte heuristic is a cap.
    count_input_tokens: object = field(repr=False)
    token: str = field(repr=False)
    transport: httpx.BaseTransport = field(repr=False)
    retention_verified: bool = False
    # Optional async reader(request): invokes the authorized 6.12 content bridge
    # within its transient read window. No implicit content download or OCR here.
    read_evidence: object = field(default=None, repr=False)
    # Optional synchronous billing simulation: identifiers/page numbers only.
    # It never replaces or uploads to the existing isolated local OCR engine.
    simulate_ocr: object = field(default=None, repr=False)
    # Trusted per-version pricing for incremental work, never inferred from an
    # accepted initial member. Counts/rates only; permission remains independent.
    incremental_estimate: object = field(default=None, repr=False)


@dataclass(frozen=True)
class WorkflowResult:
    status: str
    reason: str


class _NotSent(Exception):
    """Fixed safe code only; never retain an HTTP request or caller exception."""


@contextmanager
def _resource_lock(resource_id):
    key = f"analysis-resource:{resource_id}"
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", [key])
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", [key])


def _terms(attempt_id, context):
    from .incremental import latest_version, version_is_current, version_key

    attempt = AnalysisAttempt.objects.select_related(
        "job__member__batch__company_source", "job__incremental_version__resource__company_source",
    ).get(pk=attempt_id)
    member = attempt.job.target
    permit = context.permit
    expected_conditions = {"prompt_version": PROMPT_VERSION, "schema_version": ASSESSMENT_SCHEMA_VERSION,
                           "input_policy_version": evidence.EVIDENCE_POLICY_VERSION}
    if attempt.job.member_id is not None:
        batch = member.batch
        _accepted(batch, batch.company_source)
        source, snapshot, conditions = batch.company_source, batch.estimate, batch.conditions
        latest = latest_version(member.resource_id)
        if latest is not None and latest.incremental and latest.evidence_version != version_key(member.observation):
            raise _NotSent("version_superseded")
        eligible = member.eligible
    else:
        source = member.resource.company_source
        if not source.enabled:
            raise _NotSent("source_disabled")
        if not version_is_current(member):
            raise _NotSent("version_superseded")
        if context.evidence_version != member.evidence_version or context.incremental_estimate is None:
            raise _NotSent("incremental_terms_unavailable")
        snapshot, conditions, items = _snapshot(
            context.incremental_estimate, BatchConditions(**expected_conditions),
        )
        if (context.incremental_estimate.company_id != source.company_id or len(items) != 1
                or (items[0].resource_id, items[0].observation_id) != (member.resource_id, member.observation_id)
                or not snapshot["pricing_complete"]):
            raise _NotSent("estimate_changed")
        if member.estimate and (member.estimate != snapshot or member.conditions != conditions):
            raise _NotSent("estimate_changed")
        eligible = True
    if (not eligible or (permit.company_id, permit.resource_id, permit.observation_id) != (
        source.company_id, member.resource_id, member.observation_id,
    ) or not permit.ai_allowed or not context.redaction.entities_reviewed or context.retention_verified is not True):
        raise _NotSent("permission_unavailable")
    if conditions != expected_conditions:
        raise _NotSent("conditions_changed")
    validate_version_identifier(context.evidence_version)
    if context.current_version() != context.evidence_version:
        raise _NotSent("version_changed")
    model = snapshot["model"]
    validate_version_identifier(model)
    entries = [entry for entry in snapshot["eligible"]
               if entry["item"]["resource_id"] == member.resource_id
               and entry["item"]["observation_id"] == member.observation_id]
    if len(entries) != 1:
        raise _NotSent("estimate_changed")
    entry = entries[0]
    load = dict(entry["item"]["workload"])
    for key in ("instructions", "evidence"):
        value = load[key]
        load[key] = TokenEstimate(QuantityRange(**value["quantity"]), value["method"])
    for key in ("output", "ocr_pages"):
        load[key] = QuantityRange(**load[key])
    load["margin_fraction"] = Decimal(load["margin_fraction"])
    workload = Workload(**load)
    rates = tuple(Rate(model=value["model"], concept=value["concept"], usd=Decimal(value["usd"]),
                       effective_from=datetime.fromisoformat(value["effective_from"]),
                       effective_until=datetime.fromisoformat(value["effective_until"]), reference=value["reference"])
                  for value in entry["rates"])
    rebuilt = estimate_batch(company_id=permit.company_id, model=model,
                             items=(EstimateItem(member.resource_id, member.observation_id, workload),),
                             rates=rates, at=timezone.now()).eligible[0]
    if _json_value(asdict(rebuilt)) != entry:
        raise _NotSent("estimate_changed")
    if workload.ocr_mode == "billable" and not callable(context.simulate_ocr):
        raise _NotSent("ocr_simulation_unconfigured")
    if not 1 <= workload.output_token_cap <= 100_000:
        raise _NotSent("output_limit")
    return attempt, rebuilt, model


def _metadata(window, context):
    metadata = window.metadata
    permit = context.permit
    if tuple(metadata.get(key) for key in ("company_id", "resource_id", "observation_id", "provenance_id")) != (
        permit.company_id, permit.resource_id, permit.observation_id, permit.provenance_id,
    ) or metadata.get("input_policy_version") != evidence.EVIDENCE_POLICY_VERSION:
        raise _NotSent("evidence_identity")
    coverage = dict(metadata["coverage"])
    redactor = evidence._Redactor(context.redaction)
    try:
        coverage["limitations"] = [redactor.redact(text) for text in coverage["limitations"]]
    finally:
        redactor.close()
    validate_coverage(coverage)
    return coverage


def _reserve(attempt_id, context):
    from django.db.models import Q
    from .incremental import lock_job_source

    with transaction.atomic():
        # Same lock order as batch acceptance/reprocessing, then installation.
        identity = AnalysisAttempt.objects.select_related("job__member__batch__company_source").get(pk=attempt_id)
        member = identity.job.target
        if identity.job.member_id is not None:
            _batch_and_source(member.batch_id, context.permit.company_id)
        else:
            lock_job_source(identity.job, context.permit.company_id)
        attempt = AnalysisAttempt.objects.select_for_update().get(pk=attempt_id)
        if attempt.status != AnalysisAttempt.Status.PENDING:
            return None
        if AnalysisAttempt.objects.filter(
            Q(job__member__resource_id=member.resource_id)
            | Q(job__incremental_version__resource_id=member.resource_id), status=AnalysisAttempt.Status.UNCERTAIN,
        ).exclude(pk=attempt.pk).exists():
            raise _NotSent("reconciliation_required")
        _, estimate, model = _terms(attempt_id, context)
        if attempt.number == 1 and Assessment.objects.filter(
            resource_id=member.resource_id, evidence_version=context.evidence_version, automatic=True,
        ).exists():
            attempt.status = AnalysisAttempt.Status.COMPLETED
            attempt.save(update_fields=["status"])
            return None
        period = open_period(timezone.now())
        reservation = budget.reserve(period_id=period.pk, company_id=context.permit.company_id,
                                     work_id=attempt.job_id, attempt_number=attempt.number,
                                     amounts_usd=estimate.reservation_amounts())
        if reservation.status == budget.ReservationStatus.PENDING:
            return None
        if identity.job.incremental_version_id is not None and not member.estimate:
            snapshot, conditions, _ = _snapshot(context.incremental_estimate, BatchConditions(
                PROMPT_VERSION, ASSESSMENT_SCHEMA_VERSION, evidence.EVIDENCE_POLICY_VERSION,
            ))
            IncrementalVersion.objects.filter(pk=member.pk).update(estimate=snapshot, conditions=conditions)
        # Committed before transport. Even a crash between this marker and the
        # send is uncertain; a worker never infers no-send from its own restart.
        attempt.status = AnalysisAttempt.Status.UNCERTAIN
        attempt.delivered_at = attempt.delivered_at or timezone.now()
        attempt.save(update_fields=["status", "delivered_at"])
        if reservation.status == budget.ReservationStatus.REPEATED:
            return None
        return reservation.attempt_id, estimate, model


class _GuardedTransport(httpx.BaseTransport):
    def __init__(self, context, window, attempt_id, workload, model):
        self.context, self.window, self.attempt_id = context, window, attempt_id
        self.workload, self.model = workload, model
        self.started = False

    @sensitive_variables()
    def handle_request(self, request):
        try:
            if self.started or connection.in_atomic_block:
                raise _NotSent("send_boundary")
            _terms(self.attempt_id, self.context)
            if not async_to_sync(self.window.read)():
                raise _NotSent("permission_revoked")
            body = json.loads(request.content)
            count = self.context.count_input_tokens(request.content)
            if (type(count) is not int or count < 0 or count > self.workload.input_token_cap
                    or body["max_output_tokens"] != self.workload.output_token_cap
                    or body["model"] != self.model or body["store"] is not False
                    or body["tools"] != [] or body["tool_choice"] != "none"):
                raise _NotSent("input_limit")
            _terms(self.attempt_id, self.context)
            if not async_to_sync(self.window.read)():
                raise _NotSent("permission_revoked")
        except Exception:
            raise _NotSent("send_preflight_failed") from None
        self.started = True
        return self.context.transport.handle_request(request)

    def close(self):
        self.context.transport.close()


def _record_ocr_charge(ledger_id, amount):
    """Commit known OCR usage while AI remains reserved and possibly unsent.

    Same installation/period lock order and per-concept movements as settle().
    Its complete final settlement later sees these exact OCR entries as repeated.
    """
    amount = amount.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
    with transaction.atomic():
        MonthlyBudget.objects.select_for_update().get(scope="installation")
        ledger = LedgerAttempt.objects.get(pk=ledger_id)
        BudgetPeriod.objects.select_for_update().get(pk=ledger.period_id)
        entries = dict(LedgerMovement.objects.filter(attempt=ledger, concept="ocr")
                       .values_list("kind", "amount_usd"))
        maximum = entries[MovementKind.RESERVATION]
        if amount > maximum:
            raise ValueError("OCR usage exceeds its reserved maximum.")
        if MovementKind.CHARGE in entries or MovementKind.RELEASE in entries:
            if (entries.get(MovementKind.CHARGE) != amount
                    or entries.get(MovementKind.RELEASE) != maximum - amount):
                raise ValueError("OCR usage conflicts with the original attempt.")
            return amount
        LedgerMovement.record(attempt=ledger, concept="ocr", kind=MovementKind.CHARGE, amount_usd=amount)
        LedgerMovement.record(attempt=ledger, concept="ocr", kind=MovementKind.RELEASE, amount_usd=maximum - amount)
        return amount


@sensitive_variables()
def _finish(attempt_id, context, metadata, coverage, reservation, result=None, *, not_sent=False,
            ocr_charge=None):
    ledger_id, estimate, model = reservation
    if not_sent or (result is not None and result.send_state == "not_sent"):
        # A known OCR bill survives an AI pre-send failure, including a zero bill.
        outcome = "not_sent" if ocr_charge is None else "billed"
        amounts = None if ocr_charge is None else {"ai": Decimal(0), "ocr": ocr_charge}
        status = AnalysisAttempt.Status.FAILED
    elif result is not None and result.usage_status == "valid" and result.usage is not None:
        # Rates have no cached-input concept yet: never invent a caching discount.
        rates = {rate.concept: rate for rate in estimate.rates}
        # The validated send-time snapshot prices this call even across expiry
        # or month rollover; settlement always uses its original ledger attempt.
        with localcontext() as decimal_context:
            decimal_context.prec = 64
            amounts = {"ai": rates[PriceConcept.INPUT].cost(result.usage.input_tokens)
                       + rates[PriceConcept.OUTPUT].cost(result.usage.output_tokens),
                       "ocr": ocr_charge if ocr_charge is not None else Decimal(0)}
        outcome = "billed"
        status = AnalysisAttempt.Status.COMPLETED if result.status == "completed" else AnalysisAttempt.Status.FAILED
    else:
        outcome, amounts, status = "possibly_sent", None, AnalysisAttempt.Status.UNCERTAIN
    with transaction.atomic():
        budget.settle(attempt_id=ledger_id, outcome=outcome, amounts_usd=amounts)
        attempt = AnalysisAttempt.objects.select_for_update().get(pk=attempt_id)
        if result is not None and result.status == "completed" and result.assessment is not None:
            if (result.model_id, result.prompt_version, result.schema_version) != (
                model, PROMPT_VERSION, ASSESSMENT_SCHEMA_VERSION,
            ):
                raise ValueError("Provider identifiers do not match approved terms.")
            assessment = Assessment.objects.create(
                resource_id=context.permit.resource_id, observation_id=context.permit.observation_id,
                provenance_id=context.permit.provenance_id, evidence_version=context.evidence_version,
                content_attempt_id=metadata.get("content_attempt_id"), content_sha256=metadata.get("content_sha256") or "",
                automatic=attempt.number == 1, model=model, prompt_version=PROMPT_VERSION,
                schema_version=ASSESSMENT_SCHEMA_VERSION, input_policy_version=evidence.EVIDENCE_POLICY_VERSION,
                result=result.assessment, coverage=coverage,
            )
            record_assessment(assessment=assessment, attempt=attempt)
            IncrementalVersion.objects.filter(
                resource_id=context.permit.resource_id, observation_id=context.permit.observation_id,
            ).update(pending_reason="")
        attempt.status = status
        attempt.save(update_fields=["status"])
    return WorkflowResult(status, outcome)


@sensitive_variables()
async def _execute_evidence(attempt_id, context):
    outcome = WorkflowResult("pending", "evidence_unavailable")
    reservation = None
    guarded = None
    consumed = False
    ocr_charge = None

    @sensitive_variables()
    async def consume_window(window):
        nonlocal outcome, reservation, guarded, consumed, ocr_charge
        # A reader must deliver at most one window. No implicit chunking/calls.
        if consumed:
            return
        consumed = True
        fragments = await window.read()
        if not fragments:
            return
        coverage = _metadata(window, context)
        _, prepared, _ = await sync_to_async(_terms)(attempt_id, context)
        pages = ()
        if prepared.item.workload.ocr_mode == "billable":
            from content.pages import PageScope
            from content.processing import billable_ocr_pages

            scope = PageScope(context.permit.allowed_ranges, context.permit.allow_ocr)
            if any(page["method"] == "ocr" for page in coverage["pages"]) and not context.permit.allow_ocr:
                raise _NotSent("ocr_permission_unavailable")
            pages = billable_ocr_pages(coverage, scope, maximum_pages=prepared.item.workload.ocr_page_cap)
        reservation = await sync_to_async(_reserve)(attempt_id, context)
        if reservation is None:
            state = await sync_to_async(lambda: AnalysisAttempt.objects.get(pk=attempt_id).status)()
            outcome = WorkflowResult(state, "budget_unavailable" if state == "pending" else "no_new_reservation")
            return
        ledger_id, estimate, model = reservation
        if pages:
            from content.processing import OCRChargeRequest

            try:
                await sync_to_async(_terms)(attempt_id, context)
                if not await window.read():
                    raise _NotSent("ocr_permission_revoked")
            except Exception:
                outcome = await sync_to_async(_finish)(attempt_id, context, {}, coverage, reservation, not_sent=True)
                return
            # The marker and both reservation lines have committed. No operation
            # can charge before this point. Calls never receive raw evidence.
            try:
                reply = await sync_to_async(context.simulate_ocr)(OCRChargeRequest(attempt_id, estimate.item.workload.ocr_model, pages))
                if (isinstance(reply, OCRUsage) and reply.outcome == "not_sent"
                        and reply.model == estimate.item.workload.ocr_model
                        and (reply.billed_pages is None or type(reply.billed_pages) is int and reply.billed_pages == 0)):
                    outcome = await sync_to_async(_finish)(attempt_id, context, {}, coverage, reservation, not_sent=True)
                    return
                rates = {rate.concept: rate for rate in estimate.rates}
                ocr_charge = price_ocr_usage(reply, rate=rates[PriceConcept.OCR],
                                            model=estimate.item.workload.ocr_model, requested_pages=len(pages))
                ocr_charge = await sync_to_async(_record_ocr_charge)(ledger_id, ocr_charge)
            except Exception:
                # Unknown OCR submission/usage is never zero and never retried.
                outcome = WorkflowResult("uncertain", "ocr_reconciliation_required")
                return
        guarded = _GuardedTransport(context, window, attempt_id, estimate.item.workload, model)
        try:
            if not await window.read():
                raise _NotSent("permission_revoked")
            result = await sync_to_async(provider.evaluate)(
                fragments=fragments, coverage=coverage, redaction=context.redaction, model_id=model,
                max_output_tokens=estimate.item.workload.output_token_cap, token=context.token, transport=guarded,
            )
            outcome = await sync_to_async(_finish)(attempt_id, context, window.metadata, coverage, reservation, result,
                                                   ocr_charge=ocr_charge)
        except Exception:
            # The known pre-send path can release. Every other exception,
            # including failed persistence after a response, retains uncertainty.
            if not guarded.started:
                outcome = await sync_to_async(_finish)(attempt_id, context, {}, coverage, reservation, not_sent=True,
                                                       ocr_charge=ocr_charge)
            else:
                outcome = WorkflowResult("uncertain", "reconciliation_required")
        finally:
            fragments = ()

    async def consume(window):
        nonlocal outcome
        try:
            await consume_window(window)
        except _NotSent as failure:
            # The evidence bridge deliberately masks consumer exceptions. Keep
            # our fixed safe wait code before it discards transient input.
            state = await sync_to_async(lambda: AnalysisAttempt.objects.get(pk=attempt_id).status)()
            outcome = WorkflowResult(state, str(failure))

    request = evidence.EvidenceRequest(context.permit, context.redaction, consume)
    try:
        reader = context.read_evidence or evidence.consume_indexed_evidence
        await reader(request)
    except _NotSent as failure:
        state = await sync_to_async(lambda: AnalysisAttempt.objects.get(pk=attempt_id).status)()
        outcome = WorkflowResult(state, str(failure))
    except Exception:
        if reservation is not None:
            state = await sync_to_async(lambda: AnalysisAttempt.objects.get(pk=attempt_id).status)()
            outcome = WorkflowResult(state, "evidence_reader_failed")
        else:
            outcome = WorkflowResult("pending", "evidence_unavailable")
    finally:
        request.close()
    return outcome


@sensitive_variables()
def execute_attempt(*, attempt_id):
    """Task entry: only an identifier, with remote execution disabled by default."""
    require_shared_database()
    if connection.in_atomic_block:
        raise ValueError("Analysis execution requires an autocommit boundary.")
    from .incremental import select_latest_attempt

    identity = AnalysisAttempt.objects.select_related("job__member", "job__incremental_version").get(pk=attempt_id)
    with _resource_lock(identity.job.target.resource_id):
        selected = select_latest_attempt(identity)
        result = _execute_current_attempt(selected.pk)
        if selected.job.incremental_version_id is not None:
            reason = result.reason
            if result.status == "uncertain":
                reason = "reconciliation_required"
            elif result.status != "pending":
                reason = ""
            elif reason == "version_superseded":
                reason = "superseded_uninspected"
            IncrementalVersion.objects.filter(pk=selected.job.incremental_version_id).update(
                pending_reason=reason,
            )
        return result


def _execute_current_attempt(attempt_id):
    identity = AnalysisAttempt.objects.get(pk=attempt_id)
    if identity.status != AnalysisAttempt.Status.PENDING:
        return WorkflowResult(identity.status, "redelivery")
    factory = getattr(settings, "ANALYSIS_EXECUTION_CONTEXT", None)
    if not callable(factory):
        hold_delivery(attempt_id=attempt_id)
        return WorkflowResult("pending", "execution_unconfigured")
    try:
        context = factory(attempt_id=attempt_id)
        if (not isinstance(context, ExecutionContext) or not isinstance(context.transport, httpx.BaseTransport)
                or not callable(context.current_version) or not callable(context.count_input_tokens)):
            return WorkflowResult("pending", "execution_unconfigured")
        _terms(attempt_id, context)
        return async_to_sync(_execute_evidence)(attempt_id, context)
    except _NotSent as failure:
        state = AnalysisAttempt.objects.get(pk=attempt_id).status
        return WorkflowResult(state, str(failure))
    except Exception:
        # Includes caller policy/configuration errors. Never propagate their
        # message or traceback (which can include private transient values).
        state = AnalysisAttempt.objects.get(pk=attempt_id).status
        return WorkflowResult(state, "execution_unavailable")
