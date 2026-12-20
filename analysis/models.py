from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from uuid import uuid4

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator, RegexValidator
from django.db import models
from django.utils import timezone

from .pricing import utc_instant
from .schema import (
    ASSESSMENT_SCHEMA_VERSION, validate_assessment, validate_coverage, validate_version_identifier,
)

class BudgetLimit(models.Model):
    # NULL explicitly selects unlimited spending. A new budget starts at zero.
    limit_usd = models.DecimalField(
        max_digits=20,
        decimal_places=6,
        null=True,
        blank=True,
        default=Decimal("0"),
        validators=[MinValueValidator(Decimal("0"))],
    )

    class Meta:
        abstract = True
        constraints = [
            models.CheckConstraint(
                condition=models.Q(limit_usd__gte=0, limit_usd__lt=10**14)
                | models.Q(limit_usd__isnull=True),
                name="%(class)s_valid_limit",
            )
        ]


class MonthlyBudget(BudgetLimit):
    scope = models.CharField(max_length=12, primary_key=True, default="installation")

    class Meta(BudgetLimit.Meta):
        constraints = [
            *BudgetLimit.Meta.constraints,
            models.CheckConstraint(
                condition=models.Q(scope="installation"), name="budget_installation_scope"
            ),
        ]


class BudgetPeriod(BudgetLimit):
    budget = models.ForeignKey(MonthlyBudget, on_delete=models.PROTECT)
    # First calendar date of the UTC month.
    month = models.DateField()

    class Meta(BudgetLimit.Meta):
        constraints = [
            *BudgetLimit.Meta.constraints,
            models.UniqueConstraint(fields=["budget", "month"], name="unique_budget_month"),
            models.CheckConstraint(condition=models.Q(month__day=1), name="budget_month_start"),
        ]

    def ledger_totals(self, *, company=None):
        """Rebuild usage from posted movements, optionally for one company."""
        entries = LedgerMovement.objects.filter(attempt__period=self)
        if company is not None:
            entries = entries.filter(attempt__company=company)

        def amount(kind):
            return models.Sum("amount_usd", filter=models.Q(kind=kind), default=Decimal(0))

        groups = entries.values("attempt_id", "concept").annotate(
            reserved=amount(MovementKind.RESERVATION),
            charged=amount(MovementKind.CHARGE),
            released=amount(MovementKind.RELEASE),
            adjusted=amount(MovementKind.ADJUSTMENT),
        )
        reserved = consumed = Decimal(0)
        for group in groups.iterator():
            reserved += max(Decimal(0), group["reserved"] - group["charged"] - group["released"])
            consumed += group["charged"] + group["adjusted"]
        return LedgerTotals(reserved, consumed)

    def available_usd(self):
        if self.limit_usd is None:
            return None
        totals = self.ledger_totals()
        return self.limit_usd - totals.consumed_usd - totals.reserved_usd


@dataclass(frozen=True)
class LedgerTotals:
    reserved_usd: Decimal
    consumed_usd: Decimal


class LedgerAttempt(models.Model):
    """Callers reuse the work UUID across attempts and the pair across deliveries."""

    work_id = models.UUIDField()
    attempt_number = models.PositiveIntegerField()
    period = models.ForeignKey(BudgetPeriod, on_delete=models.PROTECT)
    company = models.ForeignKey("companies.Company", on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["work_id", "attempt_number"], name="unique_ledger_attempt"),
            models.CheckConstraint(condition=models.Q(attempt_number__gte=1), name="ledger_attempt_from_one"),
        ]


class CostConcept(models.TextChoices):
    AI = "ai", "AI"
    OCR = "ocr", "OCR"


class MovementKind(models.TextChoices):
    RESERVATION = "reservation", "Reservation"
    CHARGE = "charge", "Charge against reservation"
    RELEASE = "release", "Unused reservation released"
    ADJUSTMENT = "adjustment", "Additional charge"


class LedgerMovement(models.Model):
    attempt = models.ForeignKey(LedgerAttempt, on_delete=models.PROTECT)
    concept = models.CharField(max_length=3, choices=CostConcept)
    kind = models.CharField(max_length=11, choices=MovementKind)
    amount_usd = models.DecimalField(max_digits=20, decimal_places=6)
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["attempt", "concept", "kind"], name="unique_ledger_movement"),
            models.CheckConstraint(condition=models.Q(concept__in=CostConcept.values), name="ledger_ai_ocr_only"),
            models.CheckConstraint(condition=models.Q(kind__in=MovementKind.values), name="ledger_known_kind"),
            models.CheckConstraint(
                condition=models.Q(amount_usd__gte=0, amount_usd__lt=10**14), name="ledger_valid_amount"
            ),
        ]

    @classmethod
    def record(cls, *, attempt, concept, kind, amount_usd):
        """Post exact USD, rounding a maximum up and billed usage half up."""
        if not isinstance(amount_usd, Decimal) or not amount_usd.is_finite() or amount_usd < 0:
            raise ValueError("A finite, nonnegative Decimal amount is required.")
        rounding = ROUND_CEILING if kind == MovementKind.RESERVATION else ROUND_HALF_UP
        return cls.objects.create(
            attempt=attempt, concept=concept, kind=kind,
            amount_usd=amount_usd.quantize(Decimal("0.000001"), rounding=rounding),
        )


class BatchInvalidationReason(models.TextChoices):
    ESTIMATE_CHANGED = "estimate_changed", "Estimate changed"
    CONDITIONS_CHANGED = "conditions_changed", "Conditions changed"
    EVIDENCE_CHANGED = "evidence_changed", "Evidence changed"
    PERMISSION_CHANGED = "permission_changed", "Permission changed"


class InitialBatch(models.Model):
    """One frozen estimate version in a source's initial-analysis history."""

    company_source = models.ForeignKey(
        "companies.CompanySource", on_delete=models.PROTECT, related_name="initial_batches",
    )
    version = models.PositiveIntegerField()
    previous = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="replacement",
    )
    request_id = models.UUIDField()
    # Counts, public rate metadata and version identifiers only; never input text.
    estimate = models.JSONField()
    conditions = models.JSONField()
    requested_at = models.DateTimeField(default=timezone.now)
    invalidated_at = models.DateTimeField(null=True, blank=True)
    invalidation_reason = models.CharField(max_length=24, blank=True, choices=BatchInvalidationReason)

    class Meta:
        ordering = ["version"]
        constraints = [
            models.UniqueConstraint(fields=["company_source", "version"], name="unique_initial_batch_version"),
            models.UniqueConstraint(fields=["company_source", "request_id"], name="unique_initial_batch_request"),
            models.CheckConstraint(condition=models.Q(version__gte=1), name="initial_batch_version_from_one"),
            models.CheckConstraint(condition=(
                models.Q(version=1, previous__isnull=True)
                | models.Q(version__gt=1, previous__isnull=False)
            ), name="initial_batch_version_chain"),
            models.CheckConstraint(condition=(
                models.Q(invalidated_at__isnull=True, invalidation_reason="")
                | models.Q(invalidated_at__isnull=False,
                           invalidation_reason__in=BatchInvalidationReason.values,
                           invalidated_at__gte=models.F("requested_at"))
            ), name="initial_batch_invalidation_shape"),
        ]

    @property
    def status(self):
        if self.invalidated_at is not None:
            return "invalidated"
        try:
            return self.decision.action
        except BatchDecision.DoesNotExist:
            return "pending"

    def save(self, *args, **kwargs):
        if not self._state.adding and set(kwargs.get("update_fields") or ()) != {
            "invalidated_at", "invalidation_reason",
        }:
            raise ValidationError("Frozen batch terms require a new version.")
        return super().save(*args, **kwargs)


class BatchMember(models.Model):
    batch = models.ForeignKey(InitialBatch, on_delete=models.PROTECT, related_name="members")
    resource = models.ForeignKey("inventory.Resource", on_delete=models.PROTECT)
    observation = models.ForeignKey("inventory.Observation", on_delete=models.PROTECT)
    position = models.PositiveIntegerField()
    eligible = models.BooleanField()
    pending_reason = models.CharField(max_length=24, blank=True)

    class Meta:
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(fields=["batch", "resource"], name="unique_initial_batch_resource"),
            models.UniqueConstraint(fields=["batch", "position"], name="unique_initial_batch_position"),
            models.CheckConstraint(condition=(
                models.Q(eligible=True, pending_reason="")
                | (models.Q(eligible=False) & ~models.Q(pending_reason=""))
            ), name="initial_batch_member_eligibility"),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("Frozen batch members require a new version.")
        return super().save(*args, **kwargs)


class BatchDecision(models.Model):
    class Action(models.TextChoices):
        ACCEPTED = "accepted", "Accepted"
        REJECTED = "rejected", "Rejected"

    batch = models.OneToOneField(InitialBatch, on_delete=models.PROTECT, related_name="decision")
    action = models.CharField(max_length=8, choices=Action)
    decided_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(action__in=["accepted", "rejected"]),
                                   name="initial_batch_decision_action"),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("A batch decision cannot be overwritten.")
        return super().save(*args, **kwargs)


class ReviewState(models.TextChoices):
    PENDING = "pending", "Pending"
    IN_REVIEW = "in_review", "In review"
    CONFIRMED = "confirmed", "Confirmed exposure"
    FALSE_POSITIVE = "false_positive", "False positive"
    DISMISSED = "dismissed", "Dismissed"
    RESOLVED = "resolved", "Resolved"


class Assessment(models.Model):
    """Immutable redacted output for one evidence version, not a confirmation.

    The caller supplies the version identity after comparing evidence, not poll
    timestamps. Incremental selection and permission revalidation belong to 6.17.
    Manual comparisons can retain multiple assessments of the same version.
    """

    resource = models.ForeignKey("inventory.Resource", on_delete=models.PROTECT, related_name="assessments")
    observation = models.ForeignKey("inventory.Observation", on_delete=models.PROTECT, related_name="assessments")
    provenance = models.ForeignKey("inventory.Provenance", on_delete=models.PROTECT, related_name="assessments")
    content_attempt = models.ForeignKey(
        "content.DownloadAttempt", on_delete=models.PROTECT, null=True, blank=True,
        related_name="assessments",
    )
    evidence_version = models.CharField(max_length=64, validators=[validate_version_identifier])
    content_sha256 = models.CharField(
        max_length=64, blank=True,
        validators=[RegexValidator(r"\A[a-f0-9]{64}\Z", "A lowercase SHA-256 fingerprint is required.")],
    )
    automatic = models.BooleanField(default=True)
    model = models.CharField(max_length=128)
    prompt_version = models.CharField(max_length=64, validators=[validate_version_identifier])
    schema_version = models.CharField(
        max_length=64, default=ASSESSMENT_SCHEMA_VERSION, validators=[validate_version_identifier],
    )
    input_policy_version = models.CharField(max_length=64, validators=[validate_version_identifier])
    assessed_at = models.DateTimeField(default=timezone.now)
    result = models.JSONField(validators=[validate_assessment])
    coverage = models.JSONField(validators=[validate_coverage])

    class Meta:
        ordering = ["assessed_at", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["resource", "evidence_version"], condition=models.Q(automatic=True),
                name="unique_automatic_assessment_version",
            ),
            models.CheckConstraint(condition=~models.Q(model=""), name="assessment_model_required"),
            models.CheckConstraint(
                condition=~models.Q(evidence_version="") & ~models.Q(prompt_version="")
                & ~models.Q(schema_version="") & ~models.Q(input_policy_version=""),
                name="assessment_versions_required",
            ),
        ]

    @property
    def review_state(self):
        state = self.reviews.order_by("-reviewed_at", "-pk").values_list("state", flat=True).first()
        return state or ReviewState.PENDING

    @property
    def is_confirmed(self):
        return self.review_state == ReviewState.CONFIRMED

    def clean(self):
        super().clean()
        if not isinstance(self.model, str) or not self.model.strip():
            raise ValidationError({"model": "An exact model identifier is required."})
        if self.schema_version != ASSESSMENT_SCHEMA_VERSION:
            raise ValidationError({"schema_version": "This assessment schema version is unsupported."})
        try:
            self.assessed_at = utc_instant(self.assessed_at)
        except ValueError:
            raise ValidationError({"assessed_at": "An aware assessment timestamp is required."}) from None
        from inventory.models import Provenance

        if self.resource_id and self.observation_id and self.provenance_id:
            if not Provenance.objects.filter(
                pk=self.provenance_id, observation_id=self.observation_id,
                observation__resource_id=self.resource_id,
                observation__resource__company_source_id=models.F(
                    "observation__search_run_query__search_run__company_source_id"
                ),
            ).exists():
                raise ValidationError("Assessment provenance, observation and resource must share a source.")
        if self.content_attempt_id:
            from content.models import DownloadAttempt

            if not DownloadAttempt.objects.filter(
                pk=self.content_attempt_id, request__resource_id=self.resource_id,
                request__provenance_id=self.provenance_id,
                request__company_id=models.F("request__resource__company_source__company_id"),
            ).exists():
                raise ValidationError({"content_attempt": "Choose an attempt for this exact provenance."})
        # A field validator may already have rejected the JSON; avoid inspecting
        # malformed values in Model.full_clean(), which still calls clean().
        try:
            validate_coverage(self.coverage)
        except ValidationError:
            return
        if self.coverage["basis"] == "content":
            if not self.content_attempt_id or not self.content_sha256:
                raise ValidationError("Content coverage requires an attempt and content fingerprint.")
        elif self.content_attempt_id or self.content_sha256:
            raise ValidationError("Indexed-only assessment cannot claim downloaded content evidence.")

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("An assessment is immutable; record a new assessment instead.")
        self.full_clean()
        return super().save(*args, **kwargs)


class AssessmentReview(models.Model):
    """Append-only owner decision for the exact assessment reviewed.

    Web callers must supply the authenticated owner, never a provider-supplied
    identity. No review row means pending; a later assessment inherits no review.
    """

    assessment = models.ForeignKey(Assessment, on_delete=models.PROTECT, related_name="reviews")
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="assessment_reviews")
    state = models.CharField(max_length=14, choices=ReviewState)
    reason = models.CharField(max_length=1500)
    reviewed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["reviewed_at", "pk"]
        constraints = [
            models.CheckConstraint(condition=models.Q(state__in=ReviewState.values), name="assessment_review_known_state"),
            models.CheckConstraint(condition=~models.Q(reason=""), name="assessment_review_reason_required"),
        ]

    def clean(self):
        super().clean()
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise ValidationError({"reason": "A redacted reason is required for every human decision."})
        try:
            self.reviewed_at = utc_instant(self.reviewed_at)
        except ValueError:
            raise ValidationError({"reviewed_at": "An aware review timestamp is required."}) from None
        if self.reviewer_id:
            try:
                reviewer = self.reviewer
            except self._meta.get_field("reviewer").remote_field.model.DoesNotExist:
                return  # Foreign-key validation reports the missing account.
            if not reviewer.is_active or not reviewer.is_authenticated:
                raise ValidationError({"reviewer": "An active authenticated owner is required."})
        if self.assessment_id:
            assessed_at = Assessment.objects.filter(pk=self.assessment_id).values_list("assessed_at", flat=True).first()
            if assessed_at and self.reviewed_at < assessed_at:
                raise ValidationError({"reviewed_at": "A review cannot predate its assessment."})

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("A review is immutable; record a new reasoned decision instead.")
        self.full_clean()
        return super().save(*args, **kwargs)


class IncrementalVersion(models.Model):
    """Indexed change identity and event history, without document input.

    The first observation is immutable evidence provenance. Later occurrences
    share this version; all inventory events remain independently queryable.
    Initial-source history is retained here but never dispatched incrementally.
    Estimates are frozen only when an execution obtains its reservation.
    """

    resource = models.ForeignKey("inventory.Resource", on_delete=models.PROTECT, related_name="analysis_versions")
    observation = models.ForeignKey("inventory.Observation", on_delete=models.PROTECT)
    changes = models.ManyToManyField("inventory.ResourceChange", related_name="analysis_versions")
    evidence_version = models.CharField(max_length=64, validators=[validate_version_identifier])
    incremental = models.BooleanField()
    pending_reason = models.CharField(max_length=40, blank=True)
    estimate = models.JSONField(default=dict, blank=True)
    conditions = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["resource", "evidence_version"], name="unique_incremental_resource_version"),
            models.CheckConstraint(condition=~models.Q(evidence_version=""), name="incremental_version_required"),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            fields = set(kwargs.get("update_fields") or ())
            if not fields or not fields <= {"pending_reason", "estimate", "conditions"}:
                raise ValidationError("Version evidence cannot be overwritten.")
        elif self.observation.resource_id != self.resource_id:
            raise ValidationError("Version observation and resource must match.")
        return super().save(*args, **kwargs)


class AnalysisJob(models.Model):
    """Stable work UUID for either frozen initial membership or a change version."""

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    member = models.OneToOneField(
        BatchMember, on_delete=models.PROTECT, related_name="analysis_job", null=True, blank=True,
    )
    incremental_version = models.OneToOneField(
        IncrementalVersion, on_delete=models.PROTECT, related_name="analysis_job", null=True, blank=True,
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=(
                models.Q(member__isnull=False, incremental_version__isnull=True)
                | models.Q(member__isnull=True, incremental_version__isnull=False)
            ), name="analysis_job_one_target"),
        ]

    @property
    def target(self):
        return self.member if self.member_id is not None else self.incremental_version


class AnalysisAttempt(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"
        UNCERTAIN = "uncertain", "Awaiting reconciliation"

    job = models.ForeignKey(AnalysisJob, on_delete=models.PROTECT, related_name="attempts")
    number = models.PositiveIntegerField()
    # Delivery repeats this row; only an explicit new request creates a number.
    request_id = models.UUIDField()
    status = models.CharField(max_length=9, choices=Status, default=Status.PENDING)
    queue_id = models.PositiveBigIntegerField(unique=True, null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    delivered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["number"]
        constraints = [
            models.UniqueConstraint(fields=["job", "number"], name="unique_analysis_attempt_number"),
            models.UniqueConstraint(fields=["job", "request_id"], name="unique_analysis_attempt_request"),
            models.CheckConstraint(condition=models.Q(number__gte=1), name="analysis_attempt_from_one"),
            models.CheckConstraint(condition=models.Q(status__in=["pending", "completed", "failed", "uncertain"]),
                                   name="analysis_attempt_known_status"),
        ]


class BudgetExhaustionEvent(models.Model):
    """Durable notification identity; delivery belongs to the notification layer.

    An episode remains open while any recorded reservation still waits. A small
    release alone does not end it. No evidence or notification payload is stored.
    """

    period = models.ForeignKey(BudgetPeriod, on_delete=models.PROTECT)
    created_at = models.DateTimeField(default=timezone.now)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["period"], condition=models.Q(resolved_at__isnull=True),
                                    name="unique_open_budget_exhaustion"),
        ]


class PendingReservation(models.Model):
    """Identifier-only work identity plus numeric reservation terms, never input."""

    work_id = models.UUIDField()
    attempt_number = models.PositiveIntegerField()
    company = models.ForeignKey("companies.Company", on_delete=models.PROTECT)
    event = models.ForeignKey(BudgetExhaustionEvent, on_delete=models.PROTECT, related_name="waiting_work")
    amounts_usd = models.JSONField()
    created_at = models.DateTimeField(default=timezone.now)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["work_id", "attempt_number"], name="unique_pending_reservation"),
            models.CheckConstraint(condition=models.Q(attempt_number__gte=1), name="pending_attempt_from_one"),
        ]
