from django.core.exceptions import ValidationError
from django.core.validators import validate_domain_name
from django.db import models
from django.utils import timezone

from companies.models import Company
from inventory.models import Provenance, Resource


class ContentRequest(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        REJECTED = "rejected", "Rejected"

    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="content_requests")
    resource = models.ForeignKey(Resource, on_delete=models.PROTECT, related_name="content_requests")
    provenance = models.ForeignKey(
        Provenance, on_delete=models.PROTECT, related_name="content_requests"
    )
    reason = models.TextField()
    requested_at = models.DateTimeField(default=timezone.now)
    status = models.CharField(max_length=16, choices=Status, default=Status.PENDING)

    def clean(self):
        super().clean()
        if self.resource_id and self.company_id:
            if not Resource.objects.filter(
                pk=self.resource_id, company_source__company_id=self.company_id
            ).exists():
                raise ValidationError({"resource": "The resource must belong to this company."})
        if self.provenance_id and self.resource_id:
            if not Provenance.objects.filter(
                pk=self.provenance_id,
                observation__resource_id=self.resource_id,
                observation__search_run_query__search_run__company_source_id=models.F(
                    "observation__resource__company_source_id"
                ),
            ).exists():
                raise ValidationError({"provenance": "Choose a provenance of this resource."})
        if not self.reason or not self.reason.strip():
            raise ValidationError({"reason": "A reason is required."})

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


def create_content_request(*, company, resource, provenance, reason):
    return ContentRequest.objects.create(
        company=company, resource=resource, provenance=provenance, reason=reason
    )


class ServerReview(models.Model):
    """Owner's assessment of one exact hostname in a company's investigation."""

    class Classification(models.TextChoices):
        UNCERTAIN = "uncertain", "Uncertain"
        OWN = "confirmed_own", "Confirmed company server"
        THIRD_PARTY = "third_party", "Third-party server"

    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="server_reviews")
    hostname = models.CharField(max_length=253, validators=[validate_domain_name])
    alias_target = models.CharField(max_length=253, validators=[validate_domain_name], blank=True)
    classification = models.CharField(
        max_length=16, choices=Classification, default=Classification.UNCERTAIN
    )
    evidence = models.TextField(blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["company", "hostname"], name="unique_server_review"),
            models.CheckConstraint(
                condition=models.Q(classification="uncertain") | (
                    models.Q(classification__in=["confirmed_own", "third_party"],
                             reviewed_at__isnull=False) & ~models.Q(evidence="")
                ),
                name="server_classification_requires_review",
            ),
        ]

    def clean(self):
        super().clean()
        if self.alias_target and self.alias_target == self.hostname:
            raise ValidationError({"alias_target": "An alias must identify a different target."})
        if self.classification != self.Classification.UNCERTAIN:
            if not self.evidence.strip() or not self.reviewed_at:
                raise ValidationError("Classification requires dated evidence for this hostname.")
            # A previous confirmation describes one company, hostname and alias destination.
            if self.pk and ServerReview.objects.filter(pk=self.pk, reviewed_at=self.reviewed_at).exclude(
                company_id=self.company_id, hostname=self.hostname, alias_target=self.alias_target
            ).exists():
                raise ValidationError("Record a new review when changing the server or alias target.")

    def save(self, *args, **kwargs):
        update_fields = kwargs.get("update_fields")
        if update_fields and {"company", "company_id", "hostname", "alias_target"} & set(update_fields):
            if not {"classification", "evidence", "reviewed_at"} <= set(update_fields):
                raise ValidationError("Save the review together with the server or alias change.")
        self.hostname = self.hostname.lower().removesuffix(".")
        self.alias_target = self.alias_target.lower().removesuffix(".")
        self.full_clean()
        return super().save(*args, **kwargs)


class PermissionEvent(models.Model):
    """A grant is the original decision. Its uses and revocation point back to it."""

    class Action(models.TextChoices):
        ONCE = "once", "Allow once"
        STANDING = "standing", "Allow this origin"
        REJECT = "reject", "Reject"
        REVOKE = "revoke", "Revoke"
        USE = "use", "Record permission use"
        OWN = "own", "Confirmed company server access"

    request = models.ForeignKey(ContentRequest, on_delete=models.PROTECT, related_name="permission_events")
    action = models.CharField(max_length=12, choices=Action)
    grant = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="effects"
    )
    decision_id = models.UUIDField(null=True, blank=True)
    origin = models.JSONField()
    url_digest = models.CharField(max_length=64)
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["request", "decision_id"], name="unique_content_decision"),
            models.UniqueConstraint(
                fields=["grant"], condition=models.Q(action="revoke"), name="unique_content_revocation"
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(action__in=["once", "standing", "reject"], grant__isnull=True,
                             decision_id__isnull=False)
                    | models.Q(action__in=["use", "revoke"], grant__isnull=False, decision_id__isnull=True)
                    | models.Q(action="own", grant__isnull=True, decision_id__isnull=True)
                ),
                name="content_permission_event_shape",
            ),
        ]


class DownloadAttempt(models.Model):
    class State(models.TextChoices):
        READY = "ready"
        RUNNING = "running"
        WAITING = "waiting"
        COMPLETE = "complete"
        FAILED = "failed"
        REJECTED = "rejected"

    request = models.ForeignKey(ContentRequest, on_delete=models.PROTECT, related_name="downloads")
    state = models.CharField(max_length=12, choices=State, default=State.READY)
    checkpoint = models.BinaryField()
    remaining_seconds = models.FloatField(default=60)
    created_at = models.DateTimeField(default=timezone.now)


class DownloadHop(models.Model):
    attempt = models.ForeignKey(DownloadAttempt, on_delete=models.PROTECT, related_name="hops")
    origin = models.JSONField()
    url_digest = models.CharField(max_length=64)
    access = models.OneToOneField(PermissionEvent, null=True, on_delete=models.PROTECT)
    status_code = models.PositiveSmallIntegerField(null=True)
    recorded_at = models.DateTimeField(default=timezone.now)
    rejection = models.ForeignKey(
        PermissionEvent, null=True, on_delete=models.PROTECT, related_name="rejected_hops"
    )


class PageDecision(models.Model):
    class Action(models.TextChoices):
        PENDING = "pending", "Awaiting page decision"
        ALL = "all", "Analyze all pages"
        SELECT = "select", "Analyze selected pages"
        DISCARD = "discard", "Discard"

    attempt = models.OneToOneField(DownloadAttempt, on_delete=models.PROTECT, related_name="page_decision")
    page_count = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    action = models.CharField(max_length=8, choices=Action, default=Action.PENDING)
    # Inclusive, normalized intervals keep even very large selections compact.
    ranges = models.JSONField(default=list)
    ocr_if_needed = models.BooleanField(default=False)
    counted_at = models.DateTimeField(default=timezone.now)
    decided_at = models.DateTimeField(null=True)
    refetch = models.OneToOneField(
        DownloadAttempt, null=True, on_delete=models.PROTECT, related_name="authorized_pages"
    )

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(page_count__gte=10), name="page_decision_threshold"),
            models.CheckConstraint(condition=(
                models.Q(action="pending", decided_at__isnull=True, refetch__isnull=True)
                | models.Q(action="discard", decided_at__isnull=False, refetch__isnull=True)
                | models.Q(action__in=["all", "select"], decided_at__isnull=False, refetch__isnull=False)
            ), name="page_decision_state"),
        ]
