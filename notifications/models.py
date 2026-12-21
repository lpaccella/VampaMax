import re
import unicodedata
from datetime import time
from hashlib import sha256
from zoneinfo import ZoneInfo

from cryptography.fernet import InvalidToken
from django import forms
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import models, transaction
from django.db.models.lookups import Exact
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from analysis.models import Assessment, BatchMember
from analysis.pricing import utc_instant
from companies.credentials import decrypt_credential, encrypt_credential
from companies.models import iana_time_zone_choices


class AlertPolicy(models.TextChoices):
    HIGH_OR_CRITICAL = "high_or_critical", "High or critical at any confidence"


class InitialBatchPolicy(models.TextChoices):
    SUMMARY_ONLY = "summary_only", "One initial block in the daily summary"


class OperationalPolicy(models.TextChoices):
    INBOX_ONLY = "inbox_only", "Private inbox only"


class BudgetPolicy(models.TextChoices):
    ONCE_PER_EPISODE = "once_per_episode", "Once per exhaustion episode"


@sensitive_variables()
def _validate_chat_id(chat_id):
    if type(chat_id) is not int or chat_id <= 0:
        raise ValidationError("A private chat identifier is required.")


class NotificationPreferences(models.Model):
    """Installation preferences only. Transport authorization belongs to the sender."""

    scope = models.CharField(max_length=12, primary_key=True, default="installation")
    enabled = models.BooleanField(default=False)
    recipient_ciphertext = models.BinaryField(null=True, blank=True)
    # Bind confirmation to the exact randomized ciphertext, never a guessable chat ID.
    confirmed_recipient = models.BinaryField(null=True, blank=True)

    # D7-06 sets the installation schedule independently of company monitoring.
    summary_time = models.TimeField(default=time(18))
    time_zone = models.CharField(max_length=255, choices=iana_time_zone_choices, default="Europe/Paris")

    # D7-04, D7-05, D7-09 and D7-10. An unset policy is a draft only.
    alert_policy = models.CharField(
        max_length=16, choices=AlertPolicy, default=AlertPolicy.HIGH_OR_CRITICAL, blank=True,
    )
    initial_batch_policy = models.CharField(
        max_length=16, choices=InitialBatchPolicy, default=InitialBatchPolicy.SUMMARY_ONLY, blank=True,
    )
    permission_policy = models.CharField(
        max_length=16, choices=OperationalPolicy, default=OperationalPolicy.INBOX_ONLY, blank=True,
    )
    error_policy = models.CharField(
        max_length=16, choices=OperationalPolicy, default=OperationalPolicy.INBOX_ONLY, blank=True,
    )
    budget_policy = models.CharField(
        max_length=16, choices=BudgetPolicy, default=BudgetPolicy.ONCE_PER_EPISODE, blank=True,
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(scope="installation"), name="notification_installation_scope",
            ),
            models.CheckConstraint(
                # Freeze the image's IANA names in the migration, including for bulk writes.
                condition=models.Q(
                    summary_time__lte=time.max,
                    time_zone__in=[zone for zone, _ in iana_time_zone_choices()],
                ),
                name="notification_local_schedule",
            ),
            models.CheckConstraint(
                condition=~models.Q(recipient_ciphertext=b"") & (
                    models.Q(confirmed_recipient__isnull=True)
                    | models.Q(
                        recipient_ciphertext__isnull=False,
                        confirmed_recipient=models.Func(
                            "recipient_ciphertext", function="sha256", output_field=models.BinaryField(),
                        ),
                    )
                ),
                name="notification_recipient_binding",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    alert_policy__in=["", *AlertPolicy.values],
                    initial_batch_policy__in=["", *InitialBatchPolicy.values],
                    permission_policy__in=["", *OperationalPolicy.values],
                    error_policy__in=["", *OperationalPolicy.values],
                    budget_policy__in=["", *BudgetPolicy.values],
                ),
                name="notification_known_policies",
            ),
            models.CheckConstraint(
                condition=models.Q(enabled=False) | (
                    models.Q(confirmed_recipient__isnull=False)
                    & ~models.Q(alert_policy="") & ~models.Q(initial_batch_policy="")
                    & ~models.Q(permission_policy="") & ~models.Q(error_policy="")
                    & ~models.Q(budget_policy="")
                ),
                name="notification_activation_complete",
            ),
        ]

    def __str__(self):
        return "Installation notification preferences"

    @property
    def masked_recipient(self):
        return "Private chat ••••" if self.recipient_ciphertext else "Not configured"

    @sensitive_variables()
    def set_recipient(self, chat_id):
        """Replacing a destination invalidates its prior confirmation and activation."""
        _validate_chat_id(chat_id)
        if self._read_recipient() == chat_id:
            return
        self.recipient_ciphertext = encrypt_credential(str(chat_id))
        self.confirmed_recipient = None
        self.enabled = False

    @sensitive_variables()
    def _read_recipient(self):
        if not self.recipient_ciphertext:
            return None
        try:
            value = decrypt_credential(self.recipient_ciphertext)
            chat_id = int(value)
            _validate_chat_id(chat_id)
            if value == str(chat_id):
                return chat_id
        except (ImproperlyConfigured, InvalidToken, TypeError, ValueError, ValidationError):
            pass
        raise ValidationError("The protected destination is unavailable.") from None

    @sensitive_variables()
    def confirm_owner_chat(self, *, chat_id, chat_type):
        """Record a caller-verified owner chat. This performs no provider lookup."""
        _validate_chat_id(chat_id)
        if chat_type != "private" or self._read_recipient() != chat_id:
            raise ValidationError("The owner's private chat must match the configured destination.")
        self.confirmed_recipient = sha256(self.recipient_ciphertext).digest()

    def _has_confirmed_recipient(self):
        return (
            self._read_recipient() is not None
            and self.confirmed_recipient == sha256(self.recipient_ciphertext).digest()
        )

    @property
    def is_complete(self):
        try:
            self.clean_fields()
            return self.scope == "installation" and self._policies_set() and self._has_confirmed_recipient()
        except ValidationError:
            return False

    def _policies_set(self):
        return all((
            self.alert_policy, self.initial_batch_policy, self.permission_policy,
            self.error_policy, self.budget_policy,
        ))

    @property
    def is_active(self):
        return self.enabled and self.is_complete

    def clean_fields(self, exclude=None):
        # ISO parsing can normalize 24:00 to midnight and drop UTC offsets.
        if "summary_time" not in (exclude or ()):
            value = self.summary_time
            if isinstance(value, str):
                try:
                    value = forms.TimeField().clean(value)
                except ValidationError as error:
                    raise ValidationError({"summary_time": error}) from None
            if not isinstance(value, time) or value.tzinfo is not None:
                raise ValidationError({"summary_time": "Enter a local time without an offset."})
            self.summary_time = value
        super().clean_fields(exclude=exclude)

    def clean(self):
        super().clean()
        confirmed = self._has_confirmed_recipient()
        if self.enabled and not (confirmed and self._policies_set()):
            raise ValidationError({"enabled": "Complete the preferences and confirm the private chat first."})

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


class RecipientSnapshot(models.Model):
    """Keep the confirmation fingerprint from 7.11 even after a destination change."""

    recipient = models.BinaryField(max_length=32)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        abstract = True
        constraints = [
            models.CheckConstraint(
                condition=Exact(models.Func("recipient", function="octet_length", output_field=models.IntegerField()), 32),
                name="%(class)s_recipient_size",
            ),
        ]

    @staticmethod
    def current_recipient(preferences):
        if not preferences.is_active or not NotificationPreferences.objects.filter(
            pk=preferences.pk, enabled=True, confirmed_recipient=preferences.confirmed_recipient,
        ).exists():
            raise ValidationError("Current active notification preferences are required.")
        return bytes(preferences.confirmed_recipient)


class NotificationItem(RecipientSnapshot):
    """One assessed change for a destination, with or without an immediate alert."""

    company = models.ForeignKey("companies.Company", on_delete=models.PROTECT)
    resource = models.ForeignKey("inventory.Resource", on_delete=models.PROTECT)
    evidence_version = models.CharField(max_length=64)
    assessment = models.ForeignKey(Assessment, on_delete=models.PROTECT)
    batch_member = models.ForeignKey(BatchMember, null=True, blank=True, on_delete=models.PROTECT)

    class Meta(RecipientSnapshot.Meta):
        constraints = [
            *RecipientSnapshot.Meta.constraints,
            models.UniqueConstraint(
                fields=["recipient", "company", "resource", "evidence_version"],
                name="unique_notification_item_version",
            ),
            models.CheckConstraint(condition=~models.Q(evidence_version=""), name="notification_version_required"),
        ]

    @classmethod
    @transaction.atomic
    def record(cls, *, preferences, assessment, alert, batch_member=None):
        """Freeze the first policy decision. Replays never promote an item to an alert."""
        if not assessment.automatic:
            return None
        if alert and batch_member is not None:
            raise ValidationError("Initial batches are summary-only.")
        recipient = cls.current_recipient(preferences)
        item, created = cls.objects.get_or_create(
            recipient=recipient, company_id=assessment.resource.company_source.company_id,
            resource_id=assessment.resource_id, evidence_version=assessment.evidence_version,
            defaults={"assessment": assessment, "batch_member": batch_member},
        )
        if created and alert:
            NotificationEvent.objects.create(
                kind=EventKind.ALERT, recipient=recipient, scope=preferences, item=item,
            )
        return item

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("A recorded notification item cannot be changed.")
        if not Assessment.objects.filter(
            pk=self.assessment_id, automatic=True, resource_id=self.resource_id,
            resource__company_source__company_id=self.company_id, evidence_version=self.evidence_version,
        ).exists():
            raise ValidationError("The assessment must match the company, resource and evidence version.")
        if self.batch_member_id is not None and not BatchMember.objects.filter(
            pk=self.batch_member_id, resource_id=self.resource_id,
            observation_id=self.assessment.observation_id,
        ).exists():
            raise ValidationError("The initial batch member must match the assessed observation.")
        return super().save(*args, **kwargs)


class EventKind(models.TextChoices):
    ALERT = "alert", "Immediate alert"
    SUMMARY = "summary", "Daily summary"
    BUDGET = "budget", "Budget exhausted"


class DeliveryStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    SENDING = "sending", "Sending"
    SENT = "sent", "Sent"
    RETRY_WAIT = "retry_wait", "Waiting to retry"
    FAILED = "failed", "Failed"
    UNCERTAIN = "uncertain", "Delivery uncertain"


class NotificationEvent(RecipientSnapshot):
    """Delivery identity and state only. The scope never resolves the destination."""

    scope = models.ForeignKey(NotificationPreferences, on_delete=models.PROTECT)
    kind = models.CharField(max_length=7, choices=EventKind)
    status = models.CharField(max_length=10, choices=DeliveryStatus, default=DeliveryStatus.PENDING)
    # The item's unique key already includes destination, company, resource and version.
    item = models.OneToOneField(
        NotificationItem, null=True, blank=True, on_delete=models.PROTECT, related_name="alert",
    )
    local_date = models.DateField(null=True, blank=True)
    cutoff_at = models.DateTimeField(null=True, blank=True)
    time_zone = models.CharField(max_length=255, blank=True, choices=iana_time_zone_choices)
    exhaustion = models.ForeignKey(
        "analysis.BudgetExhaustionEvent", null=True, blank=True, on_delete=models.PROTECT,
    )

    class Meta(RecipientSnapshot.Meta):
        constraints = [
            *RecipientSnapshot.Meta.constraints,
            models.CheckConstraint(
                condition=models.Q(status__in=DeliveryStatus.values), name="notification_delivery_status",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(kind=EventKind.ALERT, item__isnull=False, exhaustion__isnull=True,
                             local_date__isnull=True, cutoff_at__isnull=True, time_zone="")
                    | (models.Q(kind=EventKind.SUMMARY, item__isnull=True, exhaustion__isnull=True,
                                local_date__isnull=False, cutoff_at__isnull=False) & ~models.Q(time_zone=""))
                    | models.Q(kind=EventKind.BUDGET, item__isnull=True, exhaustion__isnull=False,
                               local_date__isnull=True, cutoff_at__isnull=True, time_zone="")
                ),
                name="notification_event_target",
            ),
            models.UniqueConstraint(
                fields=["recipient", "scope", "local_date"], condition=models.Q(kind=EventKind.SUMMARY),
                name="unique_notification_summary_day",
            ),
            models.UniqueConstraint(
                fields=["recipient", "exhaustion"], condition=models.Q(kind=EventKind.BUDGET),
                name="unique_notification_budget_episode",
            ),
        ]

    @classmethod
    @transaction.atomic
    def record_budget(cls, *, preferences, exhaustion):
        event, _ = cls.objects.get_or_create(
            kind=EventKind.BUDGET, recipient=cls.current_recipient(preferences), exhaustion=exhaustion,
            defaults={"scope": preferences},
        )
        return event

    @classmethod
    @transaction.atomic
    def record_summary(cls, *, preferences, local_date, cutoff_at, items, confirmed_item_ids=()):
        """Persist the ordered selection and receipt flags supplied by the cutoff transaction."""
        recipient = cls.current_recipient(preferences)
        event, created = cls.objects.get_or_create(
            kind=EventKind.SUMMARY, recipient=recipient, scope=preferences, local_date=local_date,
            defaults={"cutoff_at": cutoff_at, "time_zone": preferences.time_zone},
        )
        if not created:
            return event
        ids = [item.pk for item in items]
        confirmed = set(confirmed_item_ids)
        eligible = NotificationItem.objects.filter(
            pk__in=ids, recipient=recipient, assessment__assessed_at__lte=event.cutoff_at,
        )
        if not ids or eligible.count() != len(ids) or not confirmed.issubset(ids):
            raise ValidationError("Select distinct items for this destination through the cutoff.")
        if confirmed and eligible.filter(pk__in=confirmed, alert__status=DeliveryStatus.SENT).count() != len(confirmed):
            raise ValidationError("Only confirmed alerts may be marked as delivered in a summary.")
        SummaryMember.objects.bulk_create([
            SummaryMember(summary=event, item_id=pk, position=index, already_alerted=pk in confirmed)
            for index, pk in enumerate(ids)
        ])
        return event

    def save(self, *args, **kwargs):
        if not self._state.adding:
            if set(kwargs.get("update_fields") or ()) != {"status"}:
                raise ValidationError("Only delivery status can change on an existing event.")
        elif self.kind == EventKind.ALERT:
            if not NotificationItem.objects.filter(
                pk=self.item_id, recipient=self.recipient, batch_member__isnull=True,
            ).exists():
                raise ValidationError("An alert requires an item for the same destination outside the initial batch.")
        elif self.kind == EventKind.SUMMARY:
            try:
                self.cutoff_at = utc_instant(self.cutoff_at)
                day = self.cutoff_at.astimezone(ZoneInfo(self.time_zone)).date()
            except (ValueError, KeyError, TypeError):
                raise ValidationError("A valid time zone and aware summary cutoff are required.") from None
            if self.local_date != day:
                raise ValidationError("The cutoff must fall on the specified local day.")
        return super().save(*args, **kwargs)


class SummaryMember(models.Model):
    """An item is assigned once, even across different daily cutoffs."""

    summary = models.ForeignKey(NotificationEvent, on_delete=models.PROTECT, related_name="members")
    item = models.OneToOneField(NotificationItem, on_delete=models.PROTECT, related_name="summary_member")
    position = models.PositiveIntegerField()
    already_alerted = models.BooleanField()

    class Meta:
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(fields=["summary", "position"], name="unique_notification_summary_position"),
        ]

    def save(self, *args, **kwargs):
        raise ValidationError("Summary membership is frozen together with its event.")


class DeliveryResult(models.TextChoices):
    ACTIVE = "active", "In progress"
    NOT_SENT = "not_sent", "Not submitted"
    ACCEPTED = "accepted", "Provider accepted"
    REJECTED = "rejected", "Provider rejected"
    UNCERTAIN = "uncertain", "Delivery uncertain"


class DeliveryError(models.TextChoices):
    INTERRUPTED = "interrupted", "Attempt interrupted"
    TIMEOUT_BEFORE_SEND = "timeout_before_send", "Timeout before submission"
    CONNECTION_FAILED = "connection_failed", "Connection failed"
    REJECTED = "rejected", "Definitive rejection"
    RATE_LIMITED = "rate_limited", "Rate limited"
    TIMEOUT = "timeout", "Timeout after possible submission"
    TRANSPORT_ERROR = "transport_error", "Transport error"
    SERVER_ERROR = "server_error", "Server error"
    INVALID_RESPONSE = "invalid_response", "Invalid response"


def _delivery_instant(value):
    try:
        return utc_instant(value)
    except (ValueError, OverflowError):
        raise ValidationError("An aware delivery timestamp is required.") from None


class DeliveryHistoryQuerySet(models.QuerySet):
    def bulk_create(self, objs, *args, **kwargs):
        # Bulk inserts and upserts skip the marker, owner and redaction checks.
        raise ValidationError("Delivery history requires an individual validated save.")

    def update(self, **kwargs):
        raise ValidationError("Delivery history requires an individual validated save.")

    def delete(self):
        raise ValidationError("Delivery history cannot be deleted.")


class DeliveryHistory(models.Model):
    objects = DeliveryHistoryQuerySet.as_manager()

    class Meta:
        abstract = True

    def delete(self, *args, **kwargs):
        raise ValidationError("Delivery history cannot be deleted.")


class DeliveryAttempt(DeliveryHistory):
    """One numbered attempt. The only receipt is the provider's message ID."""

    event = models.ForeignKey(NotificationEvent, on_delete=models.PROTECT, related_name="attempts")
    number = models.PositiveSmallIntegerField()
    started_at = models.DateTimeField(default=timezone.now)
    possible_send_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    result = models.CharField(max_length=9, choices=DeliveryResult, default=DeliveryResult.ACTIVE)
    error_code = models.CharField(max_length=24, choices=DeliveryError, blank=True)
    next_retry_at = models.DateTimeField(null=True, blank=True)
    message_id = models.PositiveBigIntegerField(null=True, blank=True)

    class Meta:
        ordering = ["number"]
        constraints = [
            models.UniqueConstraint(fields=["event", "number"], name="unique_delivery_attempt_number"),
            # Only a scheduled retry releases this slot. A receipt or uncertainty
            # keeps it occupied even after a human closes the review (D7-11).
            models.UniqueConstraint(
                fields=["event"], condition=models.Q(next_retry_at__isnull=True),
                name="unique_active_or_final_delivery",
            ),
            models.CheckConstraint(condition=models.Q(number__range=(1, 3)), name="delivery_attempt_limit"),
            models.CheckConstraint(
                condition=(
                    (models.Q(possible_send_at__isnull=True) | models.Q(possible_send_at__gte=models.F("started_at")))
                    & (models.Q(finished_at__isnull=True) | (
                        models.Q(finished_at__gte=models.F("started_at"))
                        & (models.Q(possible_send_at__isnull=True)
                           | models.Q(finished_at__gte=models.F("possible_send_at")))
                    ))
                ),
                name="delivery_attempt_chronology",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(result=DeliveryResult.ACTIVE, finished_at__isnull=True, error_code="")
                    | (models.Q(finished_at__isnull=False) & (
                        models.Q(result=DeliveryResult.NOT_SENT, possible_send_at__isnull=True,
                                 error_code=DeliveryError.INTERRUPTED)
                        | models.Q(result=DeliveryResult.NOT_SENT, error_code__in=[
                            DeliveryError.TIMEOUT_BEFORE_SEND, DeliveryError.CONNECTION_FAILED,
                        ])
                        | (models.Q(possible_send_at__isnull=False) & (
                            models.Q(result=DeliveryResult.ACCEPTED, error_code="")
                            | models.Q(result=DeliveryResult.REJECTED, error_code__in=[
                                DeliveryError.REJECTED, DeliveryError.RATE_LIMITED,
                            ])
                            | models.Q(result=DeliveryResult.UNCERTAIN, error_code__in=[
                                DeliveryError.TIMEOUT, DeliveryError.TRANSPORT_ERROR, DeliveryError.SERVER_ERROR,
                                DeliveryError.INVALID_RESPONSE, DeliveryError.INTERRUPTED,
                            ])
                        ))
                    ))
                ),
                name="delivery_attempt_result",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(result=DeliveryResult.ACCEPTED, message_id__isnull=False, message_id__gt=0)
                    | (~models.Q(result=DeliveryResult.ACCEPTED) & models.Q(message_id__isnull=True))
                ),
                name="delivery_receipt_only_on_acceptance",
            ),
            models.CheckConstraint(
                condition=models.Q(next_retry_at__isnull=True) | (
                    models.Q(number__lt=3, finished_at__isnull=False, next_retry_at__gt=models.F("finished_at"))
                    & (models.Q(result=DeliveryResult.NOT_SENT) | models.Q(error_code=DeliveryError.RATE_LIMITED))
                ),
                name="delivery_retry_after_safe_failure",
            ),
        ]

    @sensitive_variables()
    def full_clean(self, *args, **kwargs):
        # Django's default choice and integer errors interpolate the rejected input.
        if self.result not in DeliveryResult.values or self.error_code not in ["", *DeliveryError.values]:
            raise ValidationError("Use a known delivery result and a sanitized error code.")
        if type(self.number) is not int or (self.message_id is not None and type(self.message_id) is not int):
            raise ValidationError("Attempt and receipt identifiers must be integers.")
        self.started_at = _delivery_instant(self.started_at)
        for field in ("possible_send_at", "finished_at", "next_retry_at"):
            value = getattr(self, field)
            if value is not None:
                setattr(self, field, _delivery_instant(value))
        super().full_clean(*args, **kwargs)

    @transaction.atomic
    def save(self, *args, **kwargs):
        self.full_clean()
        if self._state.adding:
            if self.pk is not None or self.result != DeliveryResult.ACTIVE:
                raise ValidationError("Record an active attempt before its outcome.")
            if self.number == 1 and not NotificationEvent.objects.filter(
                pk=self.event_id, created_at__lte=self.started_at,
            ).exists():
                raise ValidationError("An attempt cannot predate its event.")
            if self.number > 1 and not DeliveryAttempt.objects.filter(
                event_id=self.event_id, number=self.number - 1, next_retry_at__lte=self.started_at,
            ).exists():
                raise ValidationError("A previous attempt must have scheduled this retry.")
        else:
            previous = DeliveryAttempt.objects.select_for_update().get(pk=self.pk)
            if (previous.finished_at is not None or previous.event_id != self.event_id
                    or previous.number != self.number or previous.started_at != self.started_at):
                raise ValidationError("The attempt identity and completed results are immutable.")
            if previous.possible_send_at != self.possible_send_at and (
                previous.possible_send_at is not None or self.finished_at is not None
            ):
                raise ValidationError("Record the possible submission once, before the result.")
        return super().save(*args, **kwargs)


class DeliveryResolution(DeliveryHistory):
    """D7-11: presence means closed without resending. The result remains uncertain."""

    attempt = models.OneToOneField(DeliveryAttempt, on_delete=models.PROTECT, related_name="resolution")
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    reviewed_at = models.DateTimeField(default=timezone.now)
    reason = models.CharField(max_length=1500)
    verification = models.CharField(max_length=1500)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(reason__regex=r"\S", verification__regex=r"\S"),
                name="delivery_resolution_evidence",
            ),
        ]

    @sensitive_variables()
    def full_clean(self, *args, **kwargs):
        # Apply the inbox's credential screening to both human statements.
        # As for assessment reviews, the owner must supply redacted text.
        from inbox.reviews import _SECRET

        self.reviewed_at = _delivery_instant(self.reviewed_at)
        for value in (self.reason, self.verification):
            text = unicodedata.normalize("NFKC", value) if isinstance(value, str) else ""
            if (not text.strip() or _SECRET.search(text)
                    or re.search(r"\d+:[\w-]{20,}|https?://|\b(?:body|payload|message|text)['\"]?\s*[:=]", text, re.I)
                    or any(unicodedata.category(char).startswith("C") and char not in "\r\n\t" for char in text)):
                raise ValidationError("Provide a redacted reason and verification without credentials or messages.")
        super().full_clean(*args, **kwargs)

    def save(self, *args, **kwargs):
        if not self._state.adding or self.pk is not None:
            raise ValidationError("A delivery resolution cannot be overwritten.")
        self.full_clean()
        if not DeliveryAttempt.objects.filter(
            pk=self.attempt_id, result=DeliveryResult.UNCERTAIN, finished_at__lte=self.reviewed_at,
        ).exists():
            raise ValidationError("Only a completed uncertain attempt can be reviewed.")
        user_model = get_user_model()
        try:
            owner = user_model.objects.only("pk", "is_active").get()
        except (user_model.DoesNotExist, user_model.MultipleObjectsReturned):
            raise ValidationError("A unique installation owner is required.") from None
        if (not self.reviewer.is_authenticated or not self.reviewer.is_active
                or not owner.is_active or self.reviewer_id != owner.pk):
            raise ValidationError("An active authenticated owner is required.")
        return super().save(*args, **kwargs)
