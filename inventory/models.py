from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.functions import SHA256

from companies.models import CompanyQuery, CompanySource

from .connectors.contracts import PageCoverage


class SearchRunStatus(models.TextChoices):
    QUEUED = "queued", "Queued"
    RUNNING = "running", "Running"
    WAITING_RETRY = "waiting_retry", "Waiting for retry"
    PAUSED = "paused", "Paused"
    COMPLETED = "completed", "Completed"
    FAILED = "failed", "Failed"


ACTIVE_SEARCH_RUN_STATUSES = (
    SearchRunStatus.QUEUED,
    SearchRunStatus.RUNNING,
    SearchRunStatus.WAITING_RETRY,
    SearchRunStatus.PAUSED,
)


class SearchCoverage(models.TextChoices):
    PENDING = "pending", "Pending"
    PARTIAL = PageCoverage.PARTIAL.value, "Partial"
    COMPLETE = PageCoverage.COMPLETE.value, "Complete"
    EMPTY = PageCoverage.EMPTY.value, "Empty"
    RESTRICTED = PageCoverage.RESTRICTED.value, "Restricted"
    FAILED = PageCoverage.FAILED.value, "Failed"


class SearchRun(models.Model):
    company_source = models.ForeignKey(
        CompanySource, on_delete=models.PROTECT, related_name="search_runs"
    )
    status = models.CharField(
        max_length=13, choices=SearchRunStatus, default=SearchRunStatus.QUEUED
    )
    coverage = models.CharField(max_length=10, choices=SearchCoverage, default=SearchCoverage.PENDING)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    reason_code = models.CharField(max_length=32, blank=True)
    reason_detail = models.TextField(blank=True)
    # Counts all requests in the run, including attempts that end in a retry.
    request_count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(status__in=SearchRunStatus.values),
                name="known_search_run_status",
            ),
            models.UniqueConstraint(
                fields=["company_source"],
                condition=models.Q(status__in=ACTIVE_SEARCH_RUN_STATUSES),
                name="unique_active_search_run_per_source",
            ),
        ]


class SearchRunQuery(models.Model):
    search_run = models.ForeignKey(SearchRun, on_delete=models.PROTECT, related_name="queries")
    # The configured query can be edited. The run owns the historical source and text.
    company_query = models.ForeignKey(
        CompanyQuery, on_delete=models.PROTECT, related_name="search_run_queries"
    )
    kind = models.CharField(max_length=8, choices=CompanyQuery.Kind)
    original_text = models.TextField()
    effective_query = models.TextField()
    # The next position to read, stored as a JSON offset or cursor.
    position = models.JSONField(null=True, blank=True)
    coverage = models.CharField(max_length=10, choices=SearchCoverage, default=SearchCoverage.PENDING)
    pages_processed = models.PositiveIntegerField(default=0)
    reference_count = models.PositiveIntegerField(default=0)
    retry_count = models.PositiveIntegerField(default=0)
    next_retry_at = models.DateTimeField(null=True, blank=True)
    reason_code = models.CharField(max_length=32, blank=True)
    reason_detail = models.TextField(blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["search_run", "company_query"], name="unique_query_per_search_run"
            ),
        ]


class Resource(models.Model):
    company_source = models.ForeignKey(
        CompanySource, on_delete=models.PROTECT, related_name="resources"
    )
    storage_type = models.TextField(db_collation="C")
    bucket = models.TextField(db_collation="C")
    path = models.TextField(db_collation="C")
    first_detected_at = models.DateTimeField()
    last_observed_at = models.DateTimeField()

    class Meta:
        constraints = [
            # Keep the exact path and bound the size of its PostgreSQL index key.
            models.UniqueConstraint(
                "company_source",
                "storage_type",
                "bucket",
                SHA256("path"),
                name="unique_storage_resource_per_company_source",
            ),
            models.CheckConstraint(
                condition=models.Q(last_observed_at__gte=models.F("first_detected_at")),
                name="resource_observation_dates_in_order",
            ),
        ]


class AttributionConfidence(models.TextChoices):
    UNCONFIRMED = "unconfirmed", "Unconfirmed"
    CONFIRMED = "confirmed", "Confirmed"


class Observation(models.Model):
    resource = models.ForeignKey(Resource, on_delete=models.PROTECT, related_name="observations")
    search_run_query = models.ForeignKey(
        SearchRunQuery, on_delete=models.PROTECT, related_name="observations"
    )
    observed_at = models.DateTimeField()
    name = models.TextField()
    size_bytes = models.PositiveBigIntegerField(null=True, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    modified_at = models.DateTimeField(null=True, blank=True)
    captured_at = models.DateTimeField(null=True, blank=True)
    publisher = models.TextField(null=True, blank=True)
    attribution_evidence = models.JSONField(default=list, blank=True)
    # Confidence that the reference relates to the company under investigation.
    attribution_confidence = models.CharField(
        max_length=11, choices=AttributionConfidence, default=AttributionConfidence.UNCONFIRMED
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["resource", "search_run_query"], name="unique_resource_per_run_query"
            ),
            models.CheckConstraint(
                condition=models.Q(attribution_confidence__in=AttributionConfidence.values),
                name="known_attribution_confidence",
            ),
        ]

    def clean(self):
        super().clean()
        try:
            resource = self.resource
            run = self.search_run_query.search_run
        except (Resource.DoesNotExist, SearchRunQuery.DoesNotExist):
            # Field validation handles missing or invalid foreign keys.
            return
        if resource.company_source_id != run.company_source_id:
            raise ValidationError(
                {"search_run_query": "The query and resource must have the same company source."}
            )


class Provenance(models.Model):
    observation = models.OneToOneField(
        Observation, on_delete=models.PROTECT, related_name="provenance"
    )
    url = models.TextField(null=True, blank=True)
    provider_id = models.TextField(null=True, blank=True)
    provider_bucket_id = models.TextField(null=True, blank=True)
