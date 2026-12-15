from zoneinfo import ZoneInfo

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods, require_safe

from .credentials import encrypt_credential
from .forms import (
    CompanyCreateForm,
    CompanyCredentialForm,
    CompanyQueryForm,
    CompanyScheduleForm,
    CompanySourcesForm,
)
from .models import Company, CompanyQuery, CompanySource, CompanySourceCredential


@never_cache
@login_required
@require_safe
def company_list(request):
    companies = Company.objects.order_by("name", "pk")
    return render(request, "companies/list.html", {"companies": companies})


@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def company_create(request):
    form = CompanyCreateForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        with transaction.atomic():
            company = form.save()
            company.domains.create(hostname=form.cleaned_data["domain"])
        return redirect("companies:detail", pk=company.pk)

    return render(request, "companies/create.html", {"form": form})


@never_cache
@login_required
@require_safe
def company_detail(request, pk):
    company = get_object_or_404(Company, pk=pk)
    domains = company.domains.order_by("hostname", "pk")
    enabled_sources = company.sources.filter(enabled=True).order_by("source")
    return render(
        request,
        "companies/detail.html",
        {"company": company, "domains": domains, "enabled_sources": enabled_sources},
    )


@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def company_schedule(request, pk):
    if request.method == "POST":
        with transaction.atomic():
            company = get_object_or_404(Company.objects.select_for_update(), pk=pk)
            action = request.POST.get("action", "save")
            if action in {"pause", "resume"}:
                form = CompanyScheduleForm(instance=company)
                if action == "resume" and company.monitor_next_due_at is None:
                    form = CompanyScheduleForm(request.POST, instance=company)
                    form.is_valid()
                    form.add_error(None, "Set a first due date and activate the monitor.")
                else:
                    company.monitor_active = action == "resume"
                    company.save(update_fields=["monitor_active"])
                    return redirect("companies:schedule", pk=company.pk)
            else:
                form = CompanyScheduleForm(
                    request.POST, instance=company, activate=action == "activate"
                )
                if action not in {"save", "activate"}:
                    form.is_valid()
                    form.add_error(None, "Unknown schedule action.")
                elif form.is_valid():
                    form.save()
                    return redirect("companies:detail", pk=company.pk)
    else:
        company = get_object_or_404(Company, pk=pk)
        form = CompanyScheduleForm(instance=company)

    company.refresh_from_db()
    next_due_local = None
    if company.monitor_next_due_at is not None:
        next_due_local = company.monitor_next_due_at.astimezone(ZoneInfo(company.time_zone))
    return render(request, "companies/schedule.html", {
        "company": company, "form": form, "next_due_local": next_due_local,
    })


@sensitive_post_parameters()
@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def company_sources(request, pk):
    if request.method == "POST" and request.POST.get("action") == "save_credential":
        return _save_source_credential(request, pk)

    form = CompanySourcesForm(request.POST) if request.method == "POST" else None
    if form is not None and form.is_valid():
        selected = set(form.cleaned_data["sources"])
        with transaction.atomic():
            # Serialize complete selection updates for this company.
            company = get_object_or_404(Company.objects.select_for_update(), pk=pk)
            company.sources.filter(enabled=True).exclude(source__in=selected).update(enabled=False)
            CompanySource.objects.bulk_create(
                [CompanySource(company=company, source=source, enabled=True) for source in selected],
                update_conflicts=True,
                update_fields=["enabled"],
                unique_fields=["company", "source"],
            )
        return redirect("companies:detail", pk=company.pk)

    return _render_company_sources(request, get_object_or_404(Company, pk=pk), form=form)


@sensitive_variables()
def _save_source_credential(request, pk):
    company = get_object_or_404(Company, pk=pk)
    form = CompanyCredentialForm(request.POST, company=company)
    if not form.is_valid():
        return _render_company_sources(
            request, company, credential_error="Select a configured source and enter a valid token."
        )

    token = form.cleaned_data["token"]
    if token:
        try:
            ciphertext = encrypt_credential(token)
        except ImproperlyConfigured:
            return _render_company_sources(
                request,
                company,
                credential_error="Credential encryption is unavailable. Check the Fernet master key file.",
                status=503,
            )
        CompanySourceCredential.objects.update_or_create(
            company_source=form.cleaned_data["company_source"], defaults={"ciphertext": ciphertext}
        )
    return redirect("companies:sources", pk=company.pk)


def _render_company_sources(request, company, *, form=None, credential_error=None, status=200):
    if form is None:
        enabled_sources = company.sources.filter(enabled=True).values_list("source", flat=True)
        form = CompanySourcesForm(initial={"sources": list(enabled_sources)})

    credentials = CompanySourceCredential.objects.filter(company_source_id=OuterRef("pk"))
    sources = company.sources.annotate(has_credential=Exists(credentials)).order_by("source")
    return render(
        request,
        "companies/sources.html",
        {
            "company": company,
            "form": form,
            "sources": sources,
            "credential_form": CompanyCredentialForm(company=company),
            "credential_error": credential_error,
        },
        status=status,
    )


@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def company_queries(request, pk, query_pk=None):
    company = get_object_or_404(Company, pk=pk)
    queries = (
        CompanyQuery.objects.filter(company_source__company=company)
        .select_related("company_source")
        .order_by("pk")
    )
    query = get_object_or_404(queries, pk=query_pk) if query_pk is not None else None
    form = CompanyQueryForm(
        request.POST if request.method == "POST" else None, company=company, instance=query
    )
    if form.is_valid():
        form.save()
        return redirect("companies:queries", pk=company.pk)

    return render(
        request,
        "companies/queries.html",
        {
            "company": company,
            "queries": queries,
            "editing": query,
            "form": form,
            "has_sources": company.sources.exists(),
        },
    )
