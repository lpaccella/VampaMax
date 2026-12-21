"""Read-only company inbox. Slice the resource queryset before loading its rows."""

from collections import defaultdict
from dataclasses import dataclass

from django.contrib.postgres.expressions import ArraySubquery
from django.core.paginator import EmptyPage, Page, Paginator
from django.db.models import Case, Exists, F, OuterRef, Prefetch, Q, Subquery, Value, When
from django.db.models.fields.json import KT
from django.db.models.functions import Coalesce

from analysis.models import Assessment, AssessmentReview, IncrementalVersion, ReviewState
from analysis.schema import PRIORITIES
from content.models import ContentRequest, DownloadAttempt, PageDecision, PermissionEvent
from content.results import _mapping, _record
from inventory.models import Observation, Resource

from .forms import InboxFilterForm


def _company_requests(company):
    return ContentRequest.objects.filter(
        company=company, resource__company_source__company=company,
        provenance__observation__resource_id=F("resource_id"),
        provenance__observation__search_run_query__search_run__company_source_id=F("resource__company_source_id"),
        provenance__observation__search_run_query__company_query__company_source_id=F("resource__company_source_id"),
    ).order_by("-requested_at", "-pk")


def _latest_attempt():
    return DownloadAttempt.objects.filter(request_id=OuterRef("pk")).order_by("-created_at", "-pk")


def _pending_pages():
    # content.pages only accepts decisions for completed attempts.
    return PageDecision.objects.filter(
        attempt__state=DownloadAttempt.State.COMPLETE, action=PageDecision.Action.PENDING,
    )


def _pending_requests(company):
    # ContentRequest remains pending even after a successful download. Use
    # the latest attempt for origin/size waits and the explicit page decision.
    pages = _pending_pages().filter(attempt__request_id=OuterRef("pk"))
    events = PermissionEvent.objects.filter(request_id=OuterRef("pk"))
    return (
        _company_requests(company).filter(resource_id=OuterRef("pk"), status=ContentRequest.Status.PENDING)
        .alias(last_state=Subquery(_latest_attempt().values("state")[:1]))
        .filter(
            Q(last_state=DownloadAttempt.State.WAITING)
            | (Q(last_state__isnull=True) & ~Exists(events))
            | Exists(pages)
        )
    )


def _permission_history(requests):
    revoked = PermissionEvent.objects.filter(
        request_id=OuterRef("pk"), action=PermissionEvent.Action.REVOKE,
        grant__request_id=OuterRef("pk"), grant__action=PermissionEvent.Action.STANDING,
    ).order_by("-recorded_at", "-pk")
    return (
        requests.annotate(revoked_at=Subquery(revoked.values("recorded_at")[:1]))
        .filter(Q(status=ContentRequest.Status.REJECTED) | Q(revoked_at__isnull=False))
        .values("pk", "status", "revoked_at", path=F("resource__path"))
    )


def inbox_permissions(company, rows):
    """Expand only the visible page's request IDs and keep past decisions separate."""
    requests = _company_requests(company).filter(resource_id__in=[row.resource.pk for row in rows])
    pending_ids = [pk for row in rows for pk in row.pending_request_ids]
    pending = list(
        requests.filter(pk__in=pending_ids, status=ContentRequest.Status.PENDING)
        .annotate(last_attempt_id=Subquery(_latest_attempt().values("pk")[:1]))
        .values("pk", "requested_at", "last_attempt_id", path=F("resource__path"))
    )
    # Only waiting attempts need their checkpoint inspected. Keep destinations
    # and transfer records out of the template context.
    waits = {None: "Awaiting download permission"}
    for attempt in DownloadAttempt.objects.filter(
        pk__in=[item["last_attempt_id"] for item in pending], state=DownloadAttempt.State.WAITING,
    ):
        record = _record(attempt)
        cause = _mapping(record.get("workflow")).get("cause") or record.get("cause")
        waits[attempt.pk] = (
            "Awaiting size approval" if cause == "size_decision_required" else "Awaiting download permission"
        )

    pages = defaultdict(list)
    decisions = _pending_pages().filter(attempt__request_id__in=[item["pk"] for item in pending])
    for decision in decisions.order_by("-counted_at", "-pk").values(
        "pk", "page_count", request_id=F("attempt__request_id"),
    ):
        pages[decision["request_id"]].append(decision)
    for item in pending:
        item["pages"] = pages[item["pk"]]
        item["wait"] = waits.get(item["last_attempt_id"])
    return {"pending": pending, "history": _permission_history(requests)}


def _observations():
    return Observation.objects.filter(
        search_run_query__search_run__company_source_id=F("resource__company_source_id"),
        search_run_query__company_query__company_source_id=F("resource__company_source_id"),
    )


def inbox_resources(company):
    """One sortable resource per company source and storage identity.

    Follow analysis.incremental.latest_version in inventory run order. Repeats
    do not create a version. Initial assessments may identify the evidence by
    its exact observation, including inventory predating version tracking.
    """
    observations = _observations().filter(resource_id=OuterRef("pk")).order_by("-observed_at", "-pk")
    versions = IncrementalVersion.objects.filter(
        resource_id=OuterRef("pk"), observation__resource_id=OuterRef("pk"),
        changes__resource_id=OuterRef("pk"), changes__search_run__company_source_id=OuterRef("company_source_id"),
    ).order_by("-changes__search_run_id", "-changes__observation__observed_at", "-changes__observation_id")
    assessments = Assessment.objects.filter(
        resource_id=OuterRef("pk"), observation__resource_id=OuterRef("pk"),
        provenance__observation_id=F("observation_id"),
        observation__search_run_query__search_run__company_source_id=OuterRef("company_source_id"),
        observation__search_run_query__company_query__company_source_id=OuterRef("company_source_id"),
    ).order_by("-assessed_at", "-pk")
    # As in analysis.workflow, an incremental assessment must match the
    # version key even if a comparison reused the same observation.
    incremental = IncrementalVersion.objects.filter(
        resource_id=OuterRef("resource_id"), observation_id=OuterRef("observation_id"), incremental=True,
    )
    current = assessments.filter(
        Q(evidence_version=OuterRef("current_version"))
        | (Q(observation_id=OuterRef("version_observation_id")) & ~Exists(incremental))
    )
    reviews = AssessmentReview.objects.filter(assessment_id=OuterRef("pk")).order_by("-reviewed_at", "-pk")
    # Apply the pending default inside the assessment subquery. A version
    # without an assessment has no human review state at all.
    current = current.annotate(
        priority=KT("result__priority"),
        review_status=Coalesce(Subquery(reviews.values("state")[:1]), Value(ReviewState.PENDING)),
    ).annotate(
        priority_rank=Case(*(When(priority=p, then=Value(i)) for i, p in enumerate(PRIORITIES))),
    )
    return (
        Resource.objects.filter(company_source__company=company)
        .select_related("company_source")
        .alias(version_observation_id=Coalesce(
            Subquery(versions.values("observation_id")[:1]), Subquery(observations.values("pk")[:1]),
        ))
        .annotate(
            current_version=Subquery(versions.values("evidence_version")[:1]),
            current_assessment_id=Subquery(current.values("pk")[:1]),
            latest_assessment_id=Subquery(assessments.values("pk")[:1]),
            pending_request_ids=ArraySubquery(_pending_requests(company).values("pk")),
        )
        .alias(
            assessed_at=Subquery(current.values("assessed_at")[:1]),
            priority=Subquery(current.values("priority")[:1]),
            priority_rank=Subquery(current.values("priority_rank")[:1]),
            review_state=Subquery(current.values("review_status")[:1]),
        )
        .order_by("-last_observed_at", "pk")
    )


@dataclass(frozen=True)
class InboxRow:
    resource: Resource
    observations: tuple[Observation, ...]
    current_assessment: Assessment | None
    latest_assessment: Assessment | None
    latest_review: AssessmentReview | None

    @property
    def latest_observation(self):
        return self.observations[0] if self.observations else None

    @property
    def review_state(self):
        if self.current_assessment is None:
            return None
        return self.latest_review.state if self.latest_review else ReviewState.PENDING

    @property
    def pending_request_ids(self):
        return self.resource.pending_request_ids


def inbox_rows(resources):
    """Load a page from inbox_resources without reading entire poll histories.

    Keep the newest observation per discovery path, plus the exact provenance
    of each selected assessment. Only the current assessment supplies a review.
    """
    paths = (
        "resource_id", "search_run_query__company_query_id",
        "search_run_query__original_text", "search_run_query__effective_query",
    )
    observations = (
        _observations().select_related("provenance", "search_run_query")
        .order_by(*paths, "-observed_at", "-pk").distinct(*paths)
    )
    page = list(resources.prefetch_related(Prefetch("observations", observations, to_attr="discovery_paths")))
    ids = {
        pk for resource in page
        for pk in (resource.current_assessment_id, resource.latest_assessment_id) if pk is not None
    }
    assessments = Assessment.objects.select_related("observation__search_run_query", "provenance").in_bulk(ids)
    reviews = AssessmentReview.objects.filter(
        assessment_id__in=[item.current_assessment_id for item in page if item.current_assessment_id is not None],
    ).order_by("assessment_id", "-reviewed_at", "-pk").distinct("assessment_id")
    decisions = {review.assessment_id: review for review in reviews}
    return [
        InboxRow(
            resource=resource,
            observations=tuple(sorted(
                resource.discovery_paths, key=lambda item: (item.observed_at, item.pk), reverse=True,
            )),
            current_assessment=assessments.get(resource.current_assessment_id),
            latest_assessment=assessments.get(resource.latest_assessment_id),
            latest_review=decisions.get(resource.current_assessment_id),
        )
        for resource in page
    ]


@dataclass(frozen=True)
class InboxListing:
    form: InboxFilterForm
    page: Page | None

    @property
    def previous_query(self):
        if self.page is not None and self.page.has_previous():
            return self.form.page_query(self.page.previous_page_number())

    @property
    def next_query(self):
        if self.page is not None and self.page.has_next():
            return self.form.page_query(self.page.next_page_number())


def inbox_page(company, params):
    """Validate GET parameters, then load only the requested page of InboxRows."""
    form = InboxFilterForm(params, company=company)
    if not form.is_valid():
        return InboxListing(form, None)

    data = form.cleaned_data
    resources = inbox_resources(company)
    if data["source"]:
        resources = resources.filter(company_source=data["source"])
    if data["priority"]:
        resources = resources.filter(priority=data["priority"])
    if data["review_state"]:
        resources = resources.filter(review_state=data["review_state"])
    if data["pending_permission"]:
        pending = Exists(_pending_requests(company))
        resources = resources.filter(pending if data["pending_permission"] == "yes" else ~pending)

    field = "assessed_at" if data["date_field"] == "assessment" else "last_observed_at"
    if "start_utc" in data:
        resources = resources.filter(**{f"{field}__gte": data["start_utc"]})
    if "stop_utc" in data:
        resources = resources.filter(**{f"{field}__lt": data["stop_utc"]})

    order = data["order"] or "-last_observed_at"
    key = F("priority_rank" if order == "-priority" else order.removeprefix("-"))
    sort = key.desc(nulls_last=True) if order.startswith("-") else key.asc(nulls_last=True)
    paginator = Paginator(resources.order_by(sort, "pk"), 25)
    try:
        page = paginator.page(data["page"])
    except EmptyPage:
        form.add_error(None, "This inbox page does not exist.")
        return InboxListing(form, None)
    page.object_list = inbox_rows(page.object_list)
    return InboxListing(form, page)
