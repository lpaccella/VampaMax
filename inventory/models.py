from django.core.exceptions import ValidationError
from django.db import models, router, transaction
from django.db.models.functions import SHA256

from companies.models import Company, CompanyQuery, CompanySource, Source

from .changes import ChangeKind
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


class SearchRunOrigin(models.TextChoices):
    MANUAL = "manual", "Manual"
    SCHEDULED = "scheduled", "Scheduled"


class MetadataAccount(models.Model):
    provider = models.CharField(max_length=14, choices=Source)
    alias = models.CharField(max_length=64)
    monthly_limit = models.PositiveIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["provider", "alias"], name="unique_metadata_account"),
            models.CheckConstraint(
                condition=models.Q(monthly_limit__gt=0), name="positive_metadata_monthly_limit",
            ),
        ]


class MetadataMonthlyUsage(models.Model):
    account = models.ForeignKey(MetadataAccount, on_delete=models.PROTECT, related_name="usage")
    period_start = models.DateField()
    request_count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["account", "period_start"], name="unique_metadata_account_month",
            ),
            models.CheckConstraint(
                condition=models.Q(period_start__day=1), name="metadata_period_starts_on_first",
            ),
        ]


class SearchRun(models.Model):
    company_source = models.ForeignKey(
        CompanySource, on_delete=models.PROTECT, related_name="search_runs"
    )
    status = models.CharField(
        max_length=13, choices=SearchRunStatus, default=SearchRunStatus.QUEUED
    )
    origin = models.CharField(
        max_length=9, choices=SearchRunOrigin, default=SearchRunOrigin.MANUAL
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
                condition=models.Q(origin__in=SearchRunOrigin.values),
                name="known_search_run_origin",
            ),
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


class MonitorCycle(models.Model):
    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="monitor_cycles")
    due_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["company", "due_at"], name="unique_company_monitor_due"),
        ]


class MonitorParticipationStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    WAITING = "waiting", "Waiting"
    SKIPPED = "skipped", "Skipped"
    STARTED = "started", "Started"


class MonitorParticipation(models.Model):
    cycle = models.ForeignKey(MonitorCycle, on_delete=models.PROTECT, related_name="participations")
    company_source = models.ForeignKey(
        CompanySource, on_delete=models.PROTECT, related_name="monitor_participations"
    )
    search_run = models.OneToOneField(
        SearchRun, on_delete=models.PROTECT, related_name="monitor_participation",
        null=True, blank=True,
    )
    status = models.CharField(
        max_length=7, choices=MonitorParticipationStatus, default=MonitorParticipationStatus.PENDING
    )
    reason_code = models.CharField(max_length=32, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["cycle", "company_source"], name="unique_source_per_monitor_cycle"
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=MonitorParticipationStatus.values),
                name="known_monitor_participation_status",
            ),
        ]

    @staticmethod
    def _validate_links(using, cycle_id, company_source_id, search_run_id):
        cycle_company_id = (
            MonitorCycle.objects.using(using).filter(pk=cycle_id)
            .values_list("company_id", flat=True).first()
        )
        source_company_id = (
            CompanySource.objects.using(using).filter(pk=company_source_id)
            .values_list("company_id", flat=True).first()
        )
        if cycle_company_id and source_company_id and cycle_company_id != source_company_id:
            raise ValidationError({"company_source": "The source must belong to the cycle's company."})
        if search_run_id is not None:
            run = (
                SearchRun.objects.using(using).filter(pk=search_run_id)
                .values_list("company_source_id", "origin").first()
            )
            if run is not None and run != (company_source_id, SearchRunOrigin.SCHEDULED):
                raise ValidationError(
                    {"search_run": "The run must be scheduled and belong to the participation's source."}
                )

    def clean(self):
        super().clean()
        using = router.db_for_write(type(self), instance=self)
        self._validate_links(using, self.cycle_id, self.company_source_id, self.search_run_id)

    def save(self, *, force_insert=False, force_update=False, using=None, update_fields=None):
        using = using or router.db_for_write(type(self), instance=self)
        link_fields = ("cycle_id", "company_source_id", "search_run_id")
        if update_fields is None:
            self._validate_links(using, self.cycle_id, self.company_source_id, self.search_run_id)
        else:
            update_fields = frozenset(update_fields)
            changed_links = {
                field for field in link_fields
                if field in update_fields or field.removesuffix("_id") in update_fields
            }
            if changed_links and self.pk is not None:
                # Hold the row until the partial write so omitted links cannot change in between.
                with transaction.atomic(using=using):
                    stored_links = (
                        type(self).objects.using(using).select_for_update().filter(pk=self.pk)
                        .values(*link_fields).first() or {}
                    )
                    stored_links.update({field: getattr(self, field) for field in changed_links})
                    if len(stored_links) == len(link_fields):
                        self._validate_links(using, **stored_links)
                    return super().save(
                        force_insert=force_insert, force_update=force_update, using=using,
                        update_fields=update_fields,
                    )
        super().save(
            force_insert=force_insert, force_update=force_update, using=using,
            update_fields=update_fields,
        )


class AbsenceComparison(models.TextChoices):
    PENDING = "pending", "Pending"
    NO_BASELINE = "no_baseline", "No prior complete query"
    COMPARABLE = "comparable", "Comparable"
    INSUFFICIENT = "insufficient", "Insufficient comparable coverage"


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
    scope_fingerprint = models.CharField(max_length=64, blank=True, default="")
    absence_comparison = models.CharField(
        max_length=12, choices=AbsenceComparison, default=AbsenceComparison.PENDING
    )
    comparison_query = models.ForeignKey(
        "self", on_delete=models.PROTECT, related_name="subsequent_comparisons", null=True, blank=True
    )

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
    last_relevant_change_at = models.DateTimeField(null=True, blank=True)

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


class QueryAbsence(models.Model):
    search_run_query = models.ForeignKey(
        SearchRunQuery, on_delete=models.PROTECT, related_name="absences"
    )
    previous_observation = models.ForeignKey(
        Observation, on_delete=models.PROTECT, related_name="subsequent_absences"
    )
    recorded_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["search_run_query", "previous_observation"],
                name="unique_absence_evidence_per_run_query",
            ),
        ]


class ResourceChange(models.Model):
    resource = models.ForeignKey(Resource, on_delete=models.PROTECT, related_name="changes")
    search_run = models.ForeignKey(
        SearchRun, on_delete=models.PROTECT, related_name="resource_changes"
    )
    previous_observation = models.ForeignKey(
        Observation, on_delete=models.PROTECT, related_name="subsequent_changes", null=True, blank=True
    )
    observation = models.OneToOneField(
        Observation, on_delete=models.PROTECT, related_name="resource_change"
    )
    kind = models.CharField(
        max_length=21,
        choices=[(kind.value, kind.name.replace("_", " ").capitalize()) for kind in ChangeKind],
    )
    differing_fields = models.JSONField(default=list, blank=True)
    evidence_key = models.CharField(max_length=64, editable=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["resource", "search_run", "kind", "evidence_key"],
                name="unique_resource_change_evidence_per_run",
            ),
            models.CheckConstraint(
                condition=models.Q(kind__in=[kind.value for kind in ChangeKind]),
                name="known_resource_change_kind",
            ),
        ]
