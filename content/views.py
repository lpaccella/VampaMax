from dataclasses import asdict
from hashlib import sha256

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db.models import F
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from inventory.models import Provenance

from .forms import ContentRequestForm, PageDecisionForm, PermissionDecisionForm
from .downloads import transfer_record
from .models import ContentRequest, DownloadAttempt, PageDecision, PermissionEvent, ServerReview
from .origins import resolve_origin
from .permissions import _standing_grants, _unused_once, revoke_permission
from .services import (
    _ACTIVE, cancel_content_attempt, decide_content_pages, decide_content_permission, delivery_jobs, request_content,
)


def _origin(company, provenance):
    try:
        return resolve_origin(company=company, url=provenance.url)
    except ValidationError:
        return None


@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def provenance_requests(request, pk, resource_pk, provenance_pk):
    provenance = get_object_or_404(
        Provenance.objects.select_related("observation__resource__company_source__company"),
        pk=provenance_pk, observation__resource_id=resource_pk,
        observation__resource__company_source__company_id=pk,
        observation__search_run_query__search_run__company_source_id=F("observation__resource__company_source_id"),
    )
    resource = provenance.observation.resource
    company = resource.company_source.company
    origin = _origin(company, provenance)
    form = ContentRequestForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid() and origin:
        item = request_content(
            company=company, resource=resource, provenance=provenance, reason=form.cleaned_data["reason"]
        )
        return redirect("companies:permission", pk=pk, request_pk=item.pk)
    return render(request, "content/permission.html", {
        "company": company, "resource": resource, "provenance": provenance, "origin": origin,
        "request_form": form, "requests": provenance.content_requests.filter(
            company=company, resource=resource
        ).order_by("-requested_at", "-pk"),
    }, status=400 if request.method == "POST" else 200)


def _request(pk, request_pk):
    return get_object_or_404(
        ContentRequest.objects.select_related("company", "resource", "provenance__observation"),
        pk=request_pk, company_id=pk, resource__company_source__company_id=pk,
        provenance__observation__resource_id=F("resource_id"),
        provenance__observation__search_run_query__search_run__company_source_id=F("resource__company_source_id"),
    )


def _permission_page(request, item, form, status=200):
    origin = _origin(item.company, item.provenance)
    standing = once = None
    own = False
    if origin:
        identity = asdict(origin.identity)
        standing = _standing_grants(item.company_id, identity).first()
        once = _unused_once(item, identity, sha256(item.provenance.url.encode()).hexdigest()).first()
        own = origin.classification == ServerReview.Classification.OWN
    events = list(item.permission_events.order_by("recorded_at", "pk"))
    revoked_ids = {event.grant_id for event in events if event.action == PermissionEvent.Action.REVOKE}
    attempt = item.downloads.order_by("-pk").first()
    cancellation = None
    if attempt:
        if (transfer_record(attempt) or {}).get("workflow", {}).get("cause") == "cancelled":
            cancellation = "cancelled"
        elif delivery_jobs(attempt.pk).filter(status="doing", abort_requested=True).exists():
            cancellation = "requested"
    return render(request, "content/permission.html", {
        "company": item.company, "resource": item.resource, "provenance": item.provenance,
        "origin": origin, "item": item, "decision_form": form, "events": events,
        "revoked_ids": revoked_ids, "standing": standing, "once": once, "own": own,
        "attempt": attempt, "cancellation": cancellation, "cancellable": attempt and attempt.state in _ACTIVE,
    }, status=status)


@never_cache
@login_required
@require_safe
def permission_detail(request, pk, request_pk):
    item = _request(pk, request_pk)
    if "origin" not in request.GET:
        review = PageDecision.objects.filter(attempt__request=item).order_by("-counted_at", "-pk").first()
        if review:
            return redirect("companies:pages", pk=pk, request_pk=request_pk, decision_pk=review.pk)
    return _permission_page(request, item, PermissionDecisionForm())


@never_cache
@login_required
@require_POST
def attempt_cancel(request, pk, request_pk, attempt_pk):
    item = _request(pk, request_pk)
    try:
        cancel_content_attempt(company_id=pk, request_id=item.pk, attempt_id=attempt_pk)
    except DownloadAttempt.DoesNotExist:
        raise Http404 from None
    detail = reverse("companies:permission", kwargs={"pk": pk, "request_pk": item.pk})
    return redirect(f"{detail}?origin=1")


@never_cache
@login_required
@require_POST
def permission_decide(request, pk, request_pk):
    item = _request(pk, request_pk)
    form = PermissionDecisionForm(request.POST)
    if form.is_valid():
        try:
            decide_content_permission(company_id=pk, request_id=item.pk, **form.cleaned_data)
        except ValidationError as error:
            form.add_error(None, error)
        else:
            return redirect("companies:permission", pk=pk, request_pk=item.pk)
    return _permission_page(request, item, form, status=400)


@never_cache
@login_required
@require_POST
def permission_revoke(request, pk, request_pk, grant_pk):
    item = _request(pk, request_pk)
    grant = get_object_or_404(item.permission_events, pk=grant_pk, action=PermissionEvent.Action.STANDING)
    revoke_permission(company_id=pk, grant_id=grant.pk)
    return redirect("companies:permission", pk=pk, request_pk=item.pk)


@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def page_decision(request, pk, request_pk, decision_pk):
    item = _request(pk, request_pk)
    review = get_object_or_404(PageDecision, attempt__request=item, pk=decision_pk)
    form = PageDecisionForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            decide_content_pages(company_id=pk, request_id=item.pk, decision_id=review.pk, **form.cleaned_data)
        except ValidationError as error:
            form.add_error(None, error)
            review.refresh_from_db()
        else:
            return redirect("companies:pages", pk=pk, request_pk=request_pk, decision_pk=review.pk)
    return render(request, "content/pages.html", {"item": item, "review": review, "form": form},
                  status=400 if request.method == "POST" else 200)
