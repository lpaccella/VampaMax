from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Prefetch, Q
from django.forms import IntegerField
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from companies.models import Company, CompanySource, CompanySourceCredential, Source
from content.results import resource_attempt_history

from .access import authorize_metadata_read
from .connectors.contracts import PageReason, PageReasonCode
from .models import (
    ACTIVE_SEARCH_RUN_STATUSES, MonitorParticipation, Observation, QueryAbsence, Resource,
    ResourceChange, SearchRun, SearchRunQuery, SearchRunStatus,
)
from .runner import last_complete_at, next_pending_query
from .services import resume_search, start_search


_REASON_LABELS = {
    "access_denied": "Access to the approved metadata scope is unavailable.",
    "account_quota_exhausted": "The account's monthly request limit was reached.",
    "active_search": "A search is already active for this source.",
    "ambiguous_domain": "The query needs a domain selection.",
    "connector_pending": "A metadata connector is unavailable for this source.",
    "credential_rejected": "The provider rejected the credential.",
    "filter_restriction": "The query or page is outside the approved scope.",
    "invalid_query_kind": "The query type is invalid.",
    "invalid_response": "The provider returned an invalid response.",
    "invalid_template": "The query template is invalid.",
    "missing_domain": "The query needs a configured domain.",
    "monitor_paused": "The company monitor is paused.",
    "no_enabled_queries": "This source has no enabled queries.",
    "plan_limit": "The provider reported a plan limit.",
    "quota_exhausted": "The approved request limit was reached.",
    "rate_limited": "The provider rate-limited the request.",
    "source_disabled": "This source is disabled for this company.",
    "transient_error": "The provider is temporarily unavailable.",
    "unknown": "The provider response left the cause uncertain.",
    "unknown_variable": "The query template contains an unknown variable.",
}


def _reason_label(code, detail=""):
    # Keep the existing harmless injected-reader wording without echoing arbitrary diagnostics.
    if code == PageReasonCode.TRANSIENT_ERROR and detail == "Fixture unavailable.":
        return "Fixture unavailable."
    if code.startswith("request_in_progress:"):
        return "A metadata request is pending."
    if code or detail:
        return _REASON_LABELS.get(code, "No displayable reason is available.")
    return ""


def _search_display(run, company):
    participation = getattr(run, "monitor_participation", None)
    if participation and (
        participation.cycle.company_id != company.pk
        or participation.company_source_id != run.company_source_id
    ):
        participation = None
    return {
        "run": run,
        "cycle": participation.cycle if participation else None,
        "reason": _reason_label(run.reason_code, run.reason_detail),
    }


@never_cache
@login_required
@require_safe
def inventory_list(request, pk):
    company = get_object_or_404(Company, pk=pk)
    query_snapshots = SearchRunQuery.objects.filter(
        search_run__company_source__company=company
    ).order_by("pk")
    latest_runs = (
        SearchRun.objects.filter(company_source__company=company)
        .order_by("company_source_id", "-created_at", "-pk")
        .distinct("company_source_id")
        .select_related("monitor_participation__cycle")
        .prefetch_related(Prefetch("queries", queryset=query_snapshots))
    )
    runs_by_source = {run.company_source_id: run for run in latest_runs}
    latest_cycle = company.monitor_cycles.order_by("-due_at", "-pk").first()
    participations = (
        MonitorParticipation.objects.filter(cycle=latest_cycle, company_source__company=company)
        .select_related("cycle", "search_run__monitor_participation__cycle")
        .prefetch_related(Prefetch("search_run__queries", queryset=query_snapshots))
    ) if latest_cycle else ()
    participations_by_source = {entry.company_source_id: entry for entry in participations}
    source_coverage = []
    for source in company.sources.order_by("source"):
        run = runs_by_source.get(source.pk)
        participation = participations_by_source.get(source.pk)
        searches = [_search_display(run, company)] if run else []
        if participation and participation.search_run and participation.search_run_id != getattr(run, "pk", None):
            if participation.search_run.company_source_id == source.pk:
                searches.append(_search_display(participation.search_run, company))
        source_coverage.append({
            "source": source,
            "run": run,
            "last_complete_at": last_complete_at(source.pk),
            "participation": participation,
            "participation_reason": _reason_label(participation.reason_code) if participation else "",
            "searches": searches,
        })
    resources = (
        Resource.objects.filter(company_source__company=company)
        .select_related("company_source")
        .order_by("-last_observed_at", "pk")
    )
    return render(
        request, "inventory/list.html",
        {
            "company": company,
            "resources": resources,
            "latest_cycle": latest_cycle,
            "source_coverage": source_coverage,
            "active_statuses": ACTIVE_SEARCH_RUN_STATUSES,
            "action_notice": request.session.pop(f"inventory_notice_{pk}", ""),
            "domains": company.domains.order_by("hostname", "pk"),
        },
    )


@never_cache
@login_required
@require_safe
def resource_detail(request, pk, resource_pk):
    company = get_object_or_404(Company, pk=pk)
    resource = get_object_or_404(
        Resource.objects.select_related("company_source"),
        pk=resource_pk,
        company_source__company=company,
    )
    observations = (
        Observation.objects.filter(
            resource=resource,
            search_run_query__search_run__company_source_id=resource.company_source_id,
        )
        .select_related("search_run_query", "provenance")
        .order_by("-observed_at", "-pk")
    )
    observation_ids = observations.order_by().values("pk")
    changes = {
        change.observation_id: change
        for change in ResourceChange.objects.filter(
            Q(previous_observation_id__isnull=True) | Q(previous_observation_id__in=observation_ids),
            resource=resource,
            search_run__company_source_id=resource.company_source_id,
            observation_id__in=observation_ids,
        )
    }
    absences = QueryAbsence.objects.filter(
        previous_observation_id__in=observation_ids,
        search_run_query__search_run__company_source_id=resource.company_source_id,
    ).select_related("search_run_query").order_by("-recorded_at", "-pk")
    timeline = [
        {"at": observation.observed_at, "observation": observation, "change": changes.get(observation.pk)}
        for observation in observations
    ]
    timeline.extend({"at": absence.recorded_at, "absence": absence} for absence in absences)
    timeline.extend(
        {"at": attempt.created_at, "content_attempt": attempt}
        for attempt in resource_attempt_history(resource, observation_ids)
    )
    timeline.sort(key=lambda entry: entry["at"], reverse=True)
    return render(
        request, "inventory/detail.html",
        {"company": company, "resource": resource, "timeline": timeline},
    )


def _check_source_access(source):
    if not source.enabled:
        raise ValidationError("This source is disabled for this company.")
    if source.source != Source.GRAYHATWARFARE:
        raise ValidationError("Inventory search is unavailable for this source.")
    if not CompanySourceCredential.objects.filter(company_source=source).exists():
        raise ValidationError("Configure a credential for this company source before searching.")


def _return_to_inventory(request, company_pk, source, notice):
    request.session[f"inventory_notice_{company_pk}"] = f"{source.get_source_display()}: {notice}"
    return redirect("companies:inventory", pk=company_pk)


@never_cache
@login_required
@require_POST
def inventory_start(request, pk, source_pk):
    source = get_object_or_404(CompanySource, pk=source_pk, company_id=pk)
    try:
        _check_source_access(source)
        domain_id = IntegerField(required=False, min_value=1, max_value=2**63 - 1).clean(
            request.POST.get("domain_id")
        )
        run = start_search(source.pk, domain_id=domain_id)
        notice = f"Search #{run.pk} queued."
    except ValidationError as error:
        notice = error.messages[0]
    return _return_to_inventory(request, pk, source, notice)


@never_cache
@login_required
@require_POST
@transaction.atomic
def inventory_resume(request, pk, run_pk):
    run = get_object_or_404(
        SearchRun.objects.select_related("company_source").select_for_update(of=("self",)),
        pk=run_pk, company_source__company_id=pk,
    )
    try:
        if run.status != SearchRunStatus.PAUSED:
            raise ValidationError("Only a paused search can be resumed.")
        _check_source_access(run.company_source)
        if run.reason_code == PageReasonCode.QUOTA_EXHAUSTED:
            query = next_pending_query(run)
            if query is None or isinstance(
                authorize_metadata_read(run, query, using=settings.PROCRASTINATE_DATABASE_ALIAS),
                PageReason,
            ):
                raise ValidationError(
                    "Search remains paused. Available quota for another request could not be verified."
                )
        if not resume_search(run.pk):
            raise ValidationError("This search has no paused work to resume.")
        notice = f"Search #{run.pk} queued from its saved position."
    except ValidationError as error:
        notice = error.messages[0]
    return _return_to_inventory(request, pk, run.company_source, notice)
