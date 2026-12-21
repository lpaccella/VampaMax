from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db.models import F
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods, require_safe

from analysis.models import Assessment
from companies.models import Company

from .forms import AssessmentReviewForm
from .queries import inbox_page, inbox_permissions, inbox_resources
from .reviews import ReviewConflict, record_review


@never_cache
@login_required
@require_safe
def inbox_list(request, pk):
    company = get_object_or_404(Company, pk=pk)
    listing = inbox_page(company, request.GET)
    return render(request, "inbox/list.html", {
        "company": company,
        "listing": listing,
        "permissions": inbox_permissions(company, listing.page) if listing.page else None,
        "inbox_url": reverse("inbox:list", kwargs={"pk": company.pk}),
    })


@sensitive_post_parameters()
@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
@sensitive_variables()
def assessment_detail(request, pk, resource_pk, assessment_pk):
    company = get_object_or_404(Company, pk=pk)
    resource = get_object_or_404(inbox_resources(company), pk=resource_pk)
    assessment = get_object_or_404(
        Assessment.objects.select_related("observation"),
        pk=assessment_pk, resource=resource, observation__resource=resource,
        provenance__observation_id=F("observation_id"),
        observation__search_run_query__search_run__company_source_id=resource.company_source_id,
        observation__search_run_query__company_query__company_source_id=resource.company_source_id,
    )
    detail_url = reverse("inbox:assessment_detail", args=[company.pk, resource.pk, assessment.pk])
    errors, status = [], 200
    if request.method == "POST":
        submitted = AssessmentReviewForm(request.POST, assessment=assessment)
        if submitted.is_valid():
            try:
                record_review(
                    reviewer=request.user, company_id=company.pk, resource_id=resource.pk,
                    assessment_id=assessment.pk, state=submitted.cleaned_data["state"],
                    reason=submitted.cleaned_data["reason"],
                    expected_review_id=submitted.cleaned_data["expected_review_id"],
                )
            except Assessment.DoesNotExist:
                raise Http404 from None
            except ReviewConflict as conflict:
                errors, status = [str(conflict)], 409
            except ValidationError as error:
                errors, status = error.messages, 400
            else:
                return redirect(detail_url)
        else:
            errors = [message for messages in submitted.errors.values() for message in messages]
            status = 400

    # Use one snapshot for the history, current state and expected review ID.
    # Never echo rejected free text or resubmit a stale decision against a new ID.
    history = list(assessment.reviews.select_related("reviewer").only(
        "state", "reason", "reviewed_at", "reviewer__username",
    ).order_by("-reviewed_at", "-pk"))
    latest = history[0] if history else None
    return render(request, "inbox/detail.html", {
        "company": company, "resource": resource, "assessment": assessment,
        "detail_url": detail_url, "history": history, "latest": latest,
        "errors": errors, "conflict": status == 409,
        "form": AssessmentReviewForm(assessment=assessment, latest=latest),
    }, status=status)
