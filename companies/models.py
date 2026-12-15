from functools import cache
from zoneinfo import available_timezones

from django.core.validators import validate_domain_name
from django.db import models


@cache
def iana_time_zone_choices():
    zones = sorted(available_timezones() - {"localtime"})
    return tuple((zone, zone) for zone in zones)


class Company(models.Model):
    class MonitoringInterval(models.TextChoices):
        ONE_HOUR = "1h", "1 hour"
        SIX_HOURS = "6h", "6 hours"
        TWELVE_HOURS = "12h", "12 hours"
        TWENTY_FOUR_HOURS = "24h", "24 hours"
        FORTY_EIGHT_HOURS = "48h", "48 hours"
        ONE_WEEK = "1w", "1 week"
        FIFTEEN_DAYS = "15d", "15 days"
        ONE_CALENDAR_MONTH = "1mo", "1 calendar month"

    name = models.CharField(max_length=255)
    monitoring_interval = models.CharField(max_length=3, choices=MonitoringInterval, blank=True)
    time_zone = models.CharField(max_length=255, choices=iana_time_zone_choices, blank=True)

    monitor_active = models.BooleanField(default=False)
    monitor_next_due_at = models.DateTimeField(null=True, blank=True)
    monitor_anchor_day = models.PositiveSmallIntegerField(null=True, blank=True)
    monitor_anchor_time = models.TimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(monitor_active=False, monitor_next_due_at__isnull=True,
                             monitor_anchor_day__isnull=True, monitor_anchor_time__isnull=True)
                    | (models.Q(monitor_next_due_at__isnull=False,
                                monitor_anchor_day__isnull=False, monitor_anchor_day__gte=1, monitor_anchor_day__lte=31,
                                monitor_anchor_time__isnull=False)
                       & ~models.Q(monitoring_interval="") & ~models.Q(time_zone=""))
                ),
                name="company_monitor_schedule_consistent",
            ),
        ]

    def __str__(self):
        return self.name


class Domain(models.Model):
    # Protect linked domains while the company deletion policy is pending.
    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="domains")
    hostname = models.CharField(max_length=255, validators=[validate_domain_name])

    def __str__(self):
        return self.hostname


class Source(models.TextChoices):
    GOOGLE = "google", "Google Dorks"
    GITHUB = "github", "GitHub"
    GITLAB = "gitlab", "GitLab"
    POSTMAN = "postman", "Postman"
    SHODAN = "shodan", "Shodan"
    GRAYHATWARFARE = "grayhatwarfare", "GrayHatWarfare"
    URLSCAN = "urlscan", "urlscan.io"
    WAYBACK = "wayback", "Wayback Machine"


class CompanySource(models.Model):
    # Protect linked configuration while the company deletion policy is pending.
    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="sources")
    source = models.CharField(max_length=14, choices=Source)
    enabled = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["company", "source"], name="unique_company_source"),
            models.CheckConstraint(
                condition=models.Q(source__in=Source.values), name="known_source_id"
            ),
        ]


class CompanyQuery(models.Model):
    class Kind(models.TextChoices):
        LITERAL = "literal", "Literal"
        TEMPLATE = "template", "Template"

    company_source = models.ForeignKey(
        CompanySource, on_delete=models.PROTECT, related_name="queries"
    )
    kind = models.CharField(max_length=8, choices=Kind)
    original_text = models.TextField()
    enabled = models.BooleanField(default=False)


class CompanySourceCredential(models.Model):
    company_source = models.OneToOneField(
        CompanySource, on_delete=models.PROTECT, related_name="credential"
    )
    ciphertext = models.BinaryField()
