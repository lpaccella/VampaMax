from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Prefetch
from django.forms import IntegerField
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from companies.models import Company, CompanySource, CompanySourceCredential, Source

from .access import authorize_metadata_read
from .connectors.contracts import PageReason, PageReasonCode
from .models import (
    ACTIVE_SEARCH_RUN_STATUSES, Observation, Resource, SearchRun, SearchRunQuery, SearchRunStatus,
)
from .runner import last_complete_at, next_pending_query
from .services import resume_search, start_search


@never_cache
@login_required
@require_safe
def inventory_list(request, pk):
    company = get_object_or_404(Company, pk=pk)
    latest_runs = (
        SearchRun.objects.filter(company_source__company=company)
        .order_by("company_source_id", "-created_at", "-pk")
        .distinct("company_source_id")
        .prefetch_related(
            Prefetch(
                "queries",
                queryset=SearchRunQuery.objects.filter(
                    search_run__company_source__company=company
                ).order_by("pk"),
            )
        )
    )
    runs_by_source = {run.company_source_id: run for run in latest_runs}
    source_coverage = [
        {
            "source": source,
            "run": runs_by_source.get(source.pk),
            "last_complete_at": last_complete_at(source.pk),
        }
        for source in company.sources.order_by("source")
    ]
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
    return render(
        request, "inventory/detail.html",
        {"company": company, "resource": resource, "observations": observations},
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
