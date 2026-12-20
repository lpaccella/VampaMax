"""Commit content decisions, attempt state, and PostgreSQL queue entries together."""

import asyncio
from hashlib import sha256
import json

from asgiref.sync import sync_to_async
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.views.decorators.debug import sensitive_variables
from procrastinate.contrib.django.django_connector import DjangoConnector
from procrastinate.contrib.django.models import ProcrastinateJob
from procrastinate.manager import JobManager
from procrastinate.tasks import configure_task

from . import processing
from .downloads import _RECORD_PREFIX, create_attempt, run_attempt, transfer_record
from .models import ContentRequest, DownloadAttempt, PageDecision, PermissionEvent, create_content_request
from .pages import PageScope, decide_pages
from .permissions import _locked_request, record_decision
from .processing import ProcessingError, inspect_response
from .temporary import wait_for_processor_cleanup
from .transport import DownloadError


State = DownloadAttempt.State
_ACTIVE = (State.READY, State.WAITING, State.RUNNING)
_CANCELLED = "cancelled"


def delivery_jobs(attempt_id):
    from .tasks import deliver_content

    return ProcrastinateJob.objects.using(settings.PROCRASTINATE_DATABASE_ALIAS).filter(
        task_name=deliver_content.name, queueing_lock=f"content.attempt:{attempt_id}",
    )


def _enqueue(attempt_id):
    from .tasks import deliver_content

    using = settings.PROCRASTINATE_DATABASE_ALIAS
    lock = f"content.attempt:{attempt_id}"
    # All producers hold the request lock. The worker takes that lock after its
    # queue row becomes doing, so an existing todo row will see the decision.
    if delivery_jobs(attempt_id).filter(status="todo").exists():
        return
    configure_task(
        name=deliver_content.name, queue=deliver_content.queue,
        job_manager=JobManager(DjangoConnector(alias=using)),
        lock=lock, queueing_lock=lock,
    ).defer(attempt_id=attempt_id)


@transaction.atomic
def request_content(*, company, resource, provenance, reason):
    item = create_content_request(company=company, resource=resource, provenance=provenance, reason=reason)
    attempt = create_attempt(company_id=company.pk, request_id=item.pk)
    _enqueue(attempt.pk)
    return item


@transaction.atomic
def decide_content_permission(*, company_id, request_id, action, decision_id):
    request = _locked_request(company_id, request_id)
    replay = request.permission_events.filter(decision_id=decision_id).exists()
    decision = record_decision(company_id=company_id, request_id=request_id, action=action, decision_id=decision_id)
    if replay:
        return decision

    latest = request.downloads.order_by("-pk").first()
    if decision.action == PermissionEvent.Action.REJECT:
        if latest is not None and latest.state in (State.READY, State.WAITING):
            _save_workflow(latest, state=State.REJECTED, cause="rejected")
        return decision
    if latest is None:
        latest = create_attempt(company_id=company_id, request_id=request_id)
    elif latest.state == State.FAILED:
        workflow = (transfer_record(latest) or {}).get("workflow", {})
        if workflow.get("cause") == "interrupted" and "retry_attempt_id" not in workflow:
            _retry_interrupted(latest, company_id)
        return decision
    if latest.state in _ACTIVE and transfer_record(latest) is None:
        _enqueue(latest.pk)
    return decision


@transaction.atomic
def decide_content_pages(*, company_id, request_id, decision_id, **choice):
    request = ContentRequest.objects.select_for_update().get(pk=request_id, company_id=company_id)
    pending = PageDecision.objects.filter(pk=decision_id, attempt__request=request,
                                          action=PageDecision.Action.PENDING).exists()
    decision = decide_pages(company_id=company_id, request_id=request_id, decision_id=decision_id, **choice)
    if pending and decision.refetch_id is not None:
        _enqueue(decision.refetch_id)
    return decision


@transaction.atomic
def cancel_content_attempt(*, company_id, request_id, attempt_id):
    request = _locked_request(company_id, request_id)
    attempt = request.downloads.select_for_update().get(pk=attempt_id)
    if attempt.state not in _ACTIVE:
        return
    manager = JobManager(DjangoConnector(alias=settings.PROCRASTINATE_DATABASE_ALIAS))
    running = False
    for job in delivery_jobs(attempt_id).select_for_update().filter(status__in=("todo", "doing")).order_by("pk"):
        doing = job.status == "doing"
        if not job.abort_requested:
            manager.cancel_job_by_id(job.pk, abort=doing)
        running |= doing
    if attempt.state != State.RUNNING or not running:
        finish_cancelled(attempt)


def _save_workflow(attempt, *, state, cause, coverage=None, retry_attempt_id=None):
    transfer = transfer_record(attempt) or {}
    workflow = {"cause": cause, "coverage": processing.coverage_for_storage(coverage)}
    if retry_attempt_id is not None:
        workflow["retry_attempt_id"] = retry_attempt_id
    transfer["workflow"] = workflow
    attempt.state = state
    attempt.checkpoint = _RECORD_PREFIX + json.dumps(transfer, separators=(",", ":")).encode("ascii")
    attempt.save(update_fields=["state", "checkpoint"])


def finish_cancelled(attempt):
    # Keep the existing terminal state and controlled reason used by the
    # downloader and the inventory history. There is no new schema state.
    _save_workflow(attempt, state=State.FAILED, cause=_CANCELLED)


def _retry_interrupted(attempt, company_id):
    retry = create_attempt(company_id=company_id, request_id=attempt.request_id)
    PageDecision.objects.filter(refetch=attempt).update(refetch=retry)
    _save_workflow(attempt, state=State.FAILED, cause="interrupted", retry_attempt_id=retry.pk)
    _enqueue(retry.pk)


@transaction.atomic
def begin_delivery(attempt_id):
    """Claim the current delivery state while its caller holds the session lock."""
    attempt = DownloadAttempt.objects.filter(pk=attempt_id).first()
    if attempt is None:
        return None
    item = ContentRequest.objects.select_for_update().get(pk=attempt.request_id)
    attempt.refresh_from_db()
    transfer = transfer_record(attempt)
    if delivery_jobs(attempt_id).filter(abort_requested=True).exists():
        if (transfer or {}).get("workflow") is None:
            finish_cancelled(attempt)
        return None
    if transfer is not None and ("workflow" in transfer or transfer.get("cause") == "size_decision_required"):
        return None
    if attempt.state in (State.READY, State.WAITING):
        return item.company_id
    if attempt.state not in (State.RUNNING, State.COMPLETE, State.FAILED):
        return None
    if attempt.state == State.RUNNING and not attempt.hops.filter(access__isnull=False).exists():
        # No authorization committed, so no contact could have occurred.
        attempt.state = State.READY
        attempt.save(update_fields=["state"])
        return item.company_id

    # A previous delivery reached a possible contact but did not commit its outcome.
    # Preserve it and allow one automatic recovery with a new permission check.
    previous = item.downloads.filter(pk__lt=attempt.pk).order_by("-pk").first()
    previous_workflow = (transfer_record(previous) or {}).get("workflow", {}) if previous else {}
    if item.status != ContentRequest.Status.REJECTED and previous_workflow.get("retry_attempt_id") != attempt.pk:
        _retry_interrupted(attempt, item.company_id)
    else:
        _save_workflow(attempt, state=State.FAILED, cause="interrupted")
    return None


@sensitive_variables()
async def process_delivery(*, company_id, attempt_id, evidence=None):
    """Optional evidence is an in-memory request, never part of queued kwargs."""
    if evidence is not None:
        from analysis.evidence import preflight_evidence

        if not await preflight_evidence(evidence, company_id=company_id, attempt_id=attempt_id):
            return False
    previous = await PageDecision.objects.filter(
        refetch_id=attempt_id, attempt__request__company_id=company_id,
    ).afirst()
    coverage = None
    pending = None
    failure = None

    @sensitive_variables()
    async def consume(response):
        nonlocal coverage, pending
        if previous is not None and previous.sha256 != response.sha256:
            raise ProcessingError("version_changed")
        try:
            async with inspect_response(response, attempt_id=attempt_id) as staged:
                info = staged.info
                if info.cause != "ready":
                    coverage = {"format": info.format, "page_count": None, "pages_read": 0, "pages": []}
                elif previous is not None and previous.page_count != info.page_count:
                    raise ProcessingError("version_changed")
                elif previous is None and info.page_count >= 10:
                    pending = (info.page_count, response.sha256)
                else:
                    ranges = ((1, info.page_count),) if info.page_count else ()
                    if previous is not None and previous.action == PageDecision.Action.SELECT:
                        ranges = tuple(map(tuple, previous.ranges))
                    scope = PageScope(ranges, previous is None or previous.ocr_if_needed)
                    if evidence is None:
                        coverage = await staged.read_pages(scope)
                    else:
                        from analysis.evidence import consume_content_evidence

                        coverage = await consume_content_evidence(
                            staged, scope, company_id=company_id, attempt_id=attempt_id, request=evidence,
                            content_sha256=response.sha256,
                        )
        except ProcessingError:
            raise
        except Exception:
            raise ProcessingError("consumer_failed") from None
        finally:
            await wait_for_processor_cleanup(attempt_id, processing.SOCKETS)
        if info.cause != "ready":
            raise ProcessingError(info.cause)
        if coverage is not None and coverage["cause"] != "complete":
            raise ProcessingError(coverage["cause"])

    try:
        await _deliver_until_cancelled(company_id, attempt_id, consume)
    except ProcessingError as error:
        failure = str(error)
    except (DownloadError, ValidationError):
        # The downloader writes a controlled transfer cause before propagating.
        pass
    finally:
        # A transport deadline can interrupt the consumer's first cleanup wait.
        if evidence is not None:
            evidence.close()
        await wait_for_processor_cleanup(attempt_id, processing.SOCKETS)
    return await sync_to_async(_commit_delivery)(attempt_id, pending, coverage, failure)


async def _deliver_until_cancelled(company_id, attempt_id, consume):
    cancelled = delivery_jobs(attempt_id).filter(abort_requested=True)
    if await cancelled.aexists():
        return
    delivery = asyncio.create_task(run_attempt(company_id=company_id, attempt_id=attempt_id, consume=consume))
    try:
        while not delivery.done():
            await asyncio.wait((delivery,), timeout=0.25)
            if not delivery.done() and await cancelled.aexists():
                delivery.cancel()
                try:
                    await delivery
                except asyncio.CancelledError:
                    pass
                return
        await delivery
    finally:
        if not delivery.done():
            delivery.cancel()
            await asyncio.gather(delivery, return_exceptions=True)


@transaction.atomic
def _commit_delivery(attempt_id, pending, coverage, failure):
    attempt = DownloadAttempt.objects.get(pk=attempt_id)
    ContentRequest.objects.select_for_update().get(pk=attempt.request_id)
    attempt.refresh_from_db()
    transfer = transfer_record(attempt) or {}
    if transfer.get("workflow", {}).get("cause") == _CANCELLED:
        return delivery_jobs(attempt_id).filter(status="doing", abort_requested=True).exists()
    if delivery_jobs(attempt_id).filter(abort_requested=True).exists():
        finish_cancelled(attempt)
        return True
    if attempt.state == State.REJECTED and "workflow" in transfer:
        return False
    if attempt.state == State.WAITING and transfer_record(attempt) is None:
        # Keep the encrypted destination checkpoint so a later permission can resume it.
        return
    if attempt.state == State.COMPLETE and pending is not None:
        count, digest = pending
        PageDecision.objects.create(attempt=attempt, page_count=count, sha256=digest)
    if failure:
        cause = failure
    elif pending is not None and attempt.state == State.COMPLETE:
        cause = "awaiting_pages"
    else:
        cause = transfer.get("cause", attempt.state)
    _save_workflow(attempt, state=attempt.state, cause=cause, coverage=coverage)
