from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from companies.models import Company, CompanyQuery, Source

from .absence import ScopedPageResult
from .connectors.contracts import (
    NormalizedReference, PageCoverage, PageReason, PageReasonCode, StorageLocation,
)
from .dispatch import claim_due_cycles
from .models import (
    MonitorCycle, MonitorParticipation, MonitorParticipationStatus, Resource, SearchRunOrigin,
)
from .runner import create_search_run, run_next_page_with_retry


class MonitorViewTests(TestCase):
    baseline_at = datetime(2027, 2, 1, 9, tzinfo=UTC)
    next_at = baseline_at + timedelta(days=1)
    published_at = datetime(2027, 1, 15, 8, tzinfo=UTC)
    reference = NormalizedReference(
        name="Guide.txt",
        storage=StorageLocation(storage_type="aws", bucket="fixture", path="Public/Guide.txt"),
        url="https://objects.example/guide.txt",
        provider_id="00042",
        size_bytes=100,
        published_at=published_at,
        modified_at=datetime(2027, 1, 10, 8, tzinfo=UTC),
    )

    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_user(username="monitor-owner")
        cls.company = Company.objects.create(
            name="Bruma Nácar",
            monitor_active=True,
            monitor_next_due_at=cls.next_at,
            monitoring_interval=Company.MonitoringInterval.TWENTY_FOUR_HOURS,
            time_zone="Europe/Paris",
            monitor_anchor_day=2,
            monitor_anchor_time=time(10),
        )
        cls.source = cls.company.sources.create(source=Source.GRAYHATWARFARE, enabled=True)
        cls.source.queries.create(kind=CompanyQuery.Kind.LITERAL, original_text="Guide.txt", enabled=True)

    def setUp(self):
        self.client.force_login(self.owner)
        self.list_url = reverse("companies:inventory", args=[self.company.pk])
        self.schedule_url = reverse("companies:schedule", args=[self.company.pk])

    @staticmethod
    def read(run, coverage, at, *references, **kwargs):
        def reader(request):
            return ScopedPageResult(
                request=request, coverage=coverage, scope_key="fixture/public",
                references=references, **kwargs,
            )

        with patch("inventory.runner.timezone.now", return_value=at):
            return run_next_page_with_retry(run.pk, reader)

    def start_cycle(self, at):
        cycle = MonitorCycle.objects.create(company=self.company, due_at=at)
        run = create_search_run(self.source.pk)
        run.origin = SearchRunOrigin.SCHEDULED
        run.save(update_fields=["origin"])
        MonitorParticipation.objects.create(
            cycle=cycle, company_source=self.source, search_run=run,
            status=MonitorParticipationStatus.STARTED,
        )
        return cycle, run

    def assert_data(self, response, label, value):
        self.assertContains(response, f"<dt>{label}</dt><dd>{value}</dd>", html=True)

    def test_schedule_inventory_and_evidence_require_login_and_foreign_resource_is_hidden(self):
        run = create_search_run(self.source.pk)
        self.read(run, PageCoverage.COMPLETE, self.baseline_at, self.reference)
        resource = self.source.resources.get()
        detail_url = reverse("companies:inventory_detail", args=[self.company.pk, resource.pk])
        anonymous = Client()
        for url in (self.schedule_url, self.list_url, detail_url):
            with self.subTest(url=url):
                self.assertRedirects(anonymous.get(url), f"{reverse('login')}?next={url}")
        foreign = Company.objects.create(name="Orla Junco")
        foreign_source = foreign.sources.create(source=Source.GRAYHATWARFARE, enabled=True)
        foreign_resource = Resource.objects.create(
            company_source=foreign_source, storage_type="aws", bucket="fixture", path="Foreign.txt",
            first_detected_at=self.baseline_at, last_observed_at=self.baseline_at,
        )
        invalid_url = reverse("companies:inventory_detail", args=[self.company.pk, foreign_resource.pk])
        self.assertEqual(self.client.get(invalid_url).status_code, 404)

    def test_schedule_links_to_claimed_cycle_with_pending_participations(self):
        [cycle_id] = claim_due_cycles(clock=lambda: self.next_at)
        other = Company.objects.create(name="Orla Junco")
        foreign = other.monitor_cycles.create(due_at=self.next_at + timedelta(days=10))
        schedule = self.client.get(self.schedule_url)
        self.assertContains(
            schedule, f'<a href="{self.list_url}#monitor">View inventory and monitor</a>', html=True,
        )
        self.assertContains(schedule, "Next due 2027-02-03 10:00:00 +0100 (Europe/Paris)")
        self.assertContains(schedule, "Pause monitor")

        listing = self.client.get(self.list_url)
        self.assert_data(listing, "Next scheduled due", "2027-02-03 09:00:00 UTC")
        self.assert_data(listing, "Latest claimed cycle", f"#{cycle_id} · 2027-02-02 09:00:00 UTC")
        self.assert_data(listing, "Participation in latest claimed cycle", "Pending")
        self.assert_data(listing, "Last complete cycle", "Never")
        self.assertNotContains(listing, f"#{foreign.pk} ·")

    def test_partial_scheduled_search_keeps_the_last_success_and_sanitizes_its_reason(self):
        _, baseline = self.start_cycle(self.baseline_at)
        self.read(baseline, PageCoverage.COMPLETE, self.baseline_at, self.reference)
        cycle, run = self.start_cycle(self.next_at)
        self.read(run, PageCoverage.PARTIAL, self.next_at, self.reference, next_position=4)
        secret = "Bearer fictional-private-token"
        self.read(
            run, PageCoverage.FAILED, self.next_at,
            reason=PageReason(code=PageReasonCode.RATE_LIMITED, detail=secret, retry_after_seconds=120),
        )
        listing = self.client.get(self.list_url)
        for label, value in (
            ("Monitor cycle", f"#{cycle.pk} · 2027-02-02 09:00:00 UTC"),
            ("Coverage", "Partial"),
            ("Pages processed", "1"),
            ("Next position", "4"),
            ("Next retry", "2027-02-02 09:02:00 UTC"),
            ("Last complete cycle", "2027-02-01 09:00:00 UTC"),
            ("Reason", "The provider rate-limited the request."),
        ):
            self.assert_data(listing, label, value)
        self.assertNotContains(listing, secret)

    def test_wait_reasons_map_to_safe_text_and_unknown_codes_are_not_echoed(self):
        cycle, run = self.start_cycle(self.next_at)
        extra_source = self.company.sources.create(source=Source.WAYBACK, enabled=True)
        participation = MonitorParticipation.objects.create(
            cycle=cycle, company_source=extra_source, status=MonitorParticipationStatus.WAITING,
            reason_code="connector_pending",
        )
        secret = "fictional-secret-in-diagnostic"
        for code, label in (
            ("account_quota_exhausted", "The account's monthly request limit was reached."),
            ("credential_rejected", "The provider rejected the credential."),
            ("transient_error", "The provider is temporarily unavailable."),
            (secret, "No displayable reason is available."),
        ):
            with self.subTest(code=code):
                type(run).objects.filter(pk=run.pk).update(reason_code=code, reason_detail=secret)
                listing = self.client.get(self.list_url)
                self.assert_data(listing, "Reason", label)
                self.assertNotContains(listing, secret)
        self.assert_data(listing, "Dispatch reason", "A metadata connector is unavailable for this source.")
        MonitorParticipation.objects.filter(pk=participation.pk).update(reason_code=secret[:32])
        listing = self.client.get(self.list_url)
        self.assert_data(listing, "Dispatch reason", "No displayable reason is available.")
        self.assertNotContains(listing, secret)

    def test_resource_timeline_distinguishes_dates_and_limits_absence_to_its_query(self):
        other_query = "  alternate guide query  "
        self.source.queries.create(kind=CompanyQuery.Kind.LITERAL, original_text=other_query, enabled=True)
        _, baseline = self.start_cycle(self.baseline_at)
        for _ in range(2):
            self.read(baseline, PageCoverage.COMPLETE, self.baseline_at, self.reference)
        resource = self.source.resources.get()
        detail_url = reverse("companies:inventory_detail", args=[self.company.pk, resource.pk])
        self.assert_data(self.client.get(detail_url), "Last relevant change", "Unknown")

        changed = replace(
            self.reference, size_bytes=120, modified_at=datetime(2027, 1, 11, 8, tzinfo=UTC),
        )
        _, second = self.start_cycle(self.next_at)
        for _ in range(2):
            self.read(second, PageCoverage.COMPLETE, self.next_at, changed)
        third_at = self.next_at + timedelta(days=1)
        _, third = self.start_cycle(third_at)
        self.read(third, PageCoverage.EMPTY, third_at)
        self.read(third, PageCoverage.COMPLETE, third_at + timedelta(hours=1), changed)

        listing = self.client.get(self.list_url)
        self.assertContains(listing, f'<a href="{detail_url}">Public/Guide.txt</a>', html=True)
        detail = self.client.get(detail_url)
        for label, value in (
            ("Published at", "2027-01-15 08:00:00 UTC"),
            ("Captured at", "Unknown"),
            ("Last observation", "2027-02-03 10:00:00 UTC"),
            ("Last relevant change", "2027-02-02 09:00:00 UTC"),
            ("Relevant change recorded at", "2027-02-02 09:00:00 UTC"),
            ("Absence recorded at", "2027-02-03 09:00:00 UTC"),
        ):
            self.assert_data(detail, label, value)
        self.assertContains(detail, "Absent from this query", count=1)
        absence = third.queries.get(effective_query=self.reference.name).absences.get()
        self.assertContains(detail, f'href="#observation-{absence.previous_observation_id}"')
        html = detail.content.decode()
        self.assertLess(html.index("2027-02-03 10:00:00 UTC", html.index("Evidence timeline")),
                        html.index("Absent from this query"))
        absence_entry = html.split("Absent from this query", 1)[1].split("</article>", 1)[0]
        self.assertIn("<code>Guide.txt</code>", absence_entry)
        self.assertNotIn(other_query, absence_entry)
        self.assertContains(detail, f"<code>{other_query}</code>")
