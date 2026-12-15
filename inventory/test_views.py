from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils.html import escape

from companies.models import Company, CompanyQuery, Source

from .connectors.contracts import (
    NormalizedReference,
    PageCoverage,
    PageReason,
    PageReasonCode,
    PageResult,
    StorageLocation,
)
from .models import AttributionConfidence, Observation, Resource
from .runner import create_search_run, run_next_page_with_retry


class InventoryViewTests(TestCase):
    first_cycle = datetime(2026, 12, 1, 8, tzinfo=UTC)
    next_cycle = first_cycle + timedelta(days=1)
    reference = NormalizedReference(
        name="Guide.txt",
        storage=StorageLocation(storage_type="aws", bucket="fixture-bucket", path="Guides/Guide.txt"),
        publisher="Taller Brisa",
        attribution_evidence=("Names Bruma Nácar and links to bruma-nacar.example.",),
        url="https://files.example/guide.txt?edition=2&language=en",
        modified_at=datetime(2026, 11, 25, 16, tzinfo=UTC),
        captured_at=datetime(2026, 11, 26, 17, tzinfo=UTC),
    )

    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_user(username="test-owner")
        cls.company = Company.objects.create(name="Bruma Nácar")
        cls.source = cls.company.sources.create(source=Source.GRAYHATWARFARE, enabled=True)
        cls.query = cls.source.queries.create(
            kind=CompanyQuery.Kind.TEMPLATE,
            original_text='  "{empresa}" "Guide"  ',
            enabled=True,
        )

    def setUp(self):
        self.client.force_login(self.owner)
        self.list_url = reverse("companies:inventory", args=[self.company.pk])

    @staticmethod
    def apply_page(run, coverage, *, at, **fields):
        def reader(request):
            return PageResult(request=request, coverage=coverage, **fields)

        with patch("inventory.runner.timezone.now", return_value=at):
            run_next_page_with_retry(run.pk, reader)

    def record_reference(self, *, source=None, reference=None):
        source = self.source if source is None else source
        reference = self.reference if reference is None else reference
        run = create_search_run(source.pk)
        self.apply_page(run, PageCoverage.COMPLETE, at=self.first_cycle, references=(reference,))
        return Resource.objects.get(company_source=source, path=reference.storage.path)

    def detail_url(self, resource):
        return reverse("companies:inventory_detail", args=[self.company.pk, resource.pk])

    def test_inventory_and_resource_require_a_session_and_are_read_only(self):
        resource = self.record_reference()
        anonymous = Client()
        for url in (self.list_url, self.detail_url(resource)):
            with self.subTest(url=url):
                self.assertRedirects(anonymous.get(url), f"{reverse('login')}?next={url}")
                self.assertEqual(self.client.post(url).status_code, 405)
                self.assertIn("no-store", self.client.get(url).headers["Cache-Control"])

    def test_resources_and_observations_are_scoped_to_the_company_route(self):
        resource = self.record_reference()
        other = Company.objects.create(name="Orla Junco")
        other_source = other.sources.create(source=Source.GITHUB, enabled=True)
        other_source.queries.create(
            kind=CompanyQuery.Kind.LITERAL, original_text="Other company query", enabled=True
        )
        foreign_resource = self.record_reference(
            source=other_source,
            reference=replace(self.reference, storage=replace(self.reference.storage, path="Other.txt")),
        )
        foreign_query = foreign_resource.observations.get().search_run_query
        # A mismatched historical observation must also stay outside this company route.
        Observation.objects.create(
            resource=resource, search_run_query=foreign_query, observed_at=self.first_cycle,
            name="Foreign observation",
        )

        listing = self.client.get(self.list_url)
        for foreign_text in ("Other.txt", "Other company query", "GitHub"):
            self.assertNotContains(listing, foreign_text)
        self.assertEqual(self.client.get(self.detail_url(foreign_resource)).status_code, 404)
        detail = self.client.get(self.detail_url(resource))
        self.assertNotContains(detail, "Foreign observation")
        self.assertNotContains(detail, "Other company query")

    def test_company_and_inventory_link_to_the_resource_with_provenance(self):
        resource = self.record_reference()
        original_text = self.query.original_text
        effective_query = '  "Bruma Nácar" "Guide"  '
        Observation.objects.filter(resource=resource).update(
            attribution_confidence=AttributionConfidence.CONFIRMED
        )
        self.query.original_text = "Edited after the search"
        self.query.save(update_fields=("original_text",))

        company = self.client.get(reverse("companies:detail", args=[self.company.pk]))
        self.assertContains(company, f'<a href="{self.list_url}">Inventory</a>', html=True)
        listing = self.client.get(self.list_url)
        detail_url = self.detail_url(resource)
        self.assertContains(listing, f'<a href="{detail_url}">Guides/Guide.txt</a>', html=True)
        detail = self.client.get(detail_url)
        self.assertTemplateUsed(detail, "inventory/detail.html")
        for rendered in (
            "GrayHatWarfare", "Taller Brisa", "<dd>Confirmed</dd>",
            str(escape(self.reference.attribution_evidence[0])),
            f"<code>{escape(original_text)}</code>",
            f"<code>{escape(effective_query)}</code>",
            f"<code>{escape(self.reference.url)}</code>",
            "2026-12-01 08:00:00 UTC", "2026-11-25 16:00:00 UTC", "2026-11-26 17:00:00 UTC",
        ):
            self.assertContains(detail, rendered)
        self.assertContains(detail, "<dt>Published at</dt><dd>Unknown</dd>", html=True)
        self.assertNotContains(detail, "Edited after the search")
        self.assertNotContains(detail, f'href="{escape(self.reference.url)}"')

    def test_all_observations_keep_their_queries_and_literal_text_is_shown_once(self):
        original_literal = '  "Guide"  '
        self.source.queries.create(
            kind=CompanyQuery.Kind.LITERAL, original_text=original_literal, enabled=True
        )
        run = create_search_run(self.source.pk)
        for at in (self.first_cycle, self.next_cycle):
            self.apply_page(run, PageCoverage.COMPLETE, at=at, references=(self.reference,))
        resource = Resource.objects.get(company_source=self.source)

        detail = self.client.get(self.detail_url(resource))

        self.assertContains(detail, "<dt>Original query</dt>", count=2)
        self.assertContains(detail, "<dt>Effective query</dt>", count=1)
        self.assertContains(detail, f"<code>{escape(original_literal)}</code>", count=1)
        self.assertContains(detail, "<dd>Unconfirmed</dd>", count=2)

    def test_external_metadata_and_queries_are_escaped(self):
        external = '<script>alert("fixture")</script>'
        observed_url = 'javascript:alert("fixture")'
        self.query.original_text = external
        self.query.save(update_fields=("original_text",))
        resource = self.record_reference(reference=replace(
            self.reference, publisher=external, attribution_evidence=(external,), url=observed_url,
        ))

        for url in (self.list_url, self.detail_url(resource)):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertContains(response, str(escape(external)))
                self.assertNotContains(response, "<script>")
        detail = self.client.get(self.detail_url(resource))
        self.assertContains(detail, f"<code>{escape(observed_url)}</code>")
        self.assertNotContains(detail, 'href="javascript:')

    def test_partial_coverage_shows_progress_reason_and_last_complete_cycle(self):
        self.record_reference()
        run = create_search_run(self.source.pk)
        self.apply_page(
            run, PageCoverage.PARTIAL, at=self.next_cycle,
            references=(self.reference,), next_position=4,
        )
        self.apply_page(
            run, PageCoverage.FAILED, at=self.next_cycle,
            reason=PageReason(code=PageReasonCode.TRANSIENT_ERROR, detail="Fixture unavailable."),
        )

        listing = self.client.get(self.list_url)

        for label, value in (
            ("Status", "Waiting for retry"), ("Coverage", "Partial"), ("Pages processed", "1"),
            ("Next position", "4"), ("Reason", "Fixture unavailable."), ("Requests", "2"),
            ("Last complete cycle", "2026-12-01 08:00:00 UTC"),
            ("Next retry", "2026-12-02 08:00:30 UTC"),
        ):
            self.assertContains(listing, f"<dt>{label}</dt><dd>{value}</dd>", html=True)

    def test_a_later_empty_cycle_keeps_the_resource_and_its_observation(self):
        resource = self.record_reference()
        complete = self.client.get(self.list_url)
        self.assertContains(complete, "<dt>Coverage</dt><dd>Complete</dd>", html=True)

        run = create_search_run(self.source.pk)
        self.apply_page(run, PageCoverage.EMPTY, at=self.next_cycle)

        empty = self.client.get(self.list_url)
        self.assertContains(empty, "<dt>Status</dt><dd>Completed</dd>", html=True)
        self.assertContains(empty, "<dt>Coverage</dt><dd>Empty</dd>", html=True)
        self.assertContains(empty, "<dt>Last complete cycle</dt><dd>2026-12-02 08:00:00 UTC</dd>", html=True)
        self.assertContains(empty, f'<a href="{self.detail_url(resource)}">Guides/Guide.txt</a>', html=True)
        self.assertNotContains(empty, "Next position")
        detail = self.client.get(self.detail_url(resource))
        self.assertContains(detail, "<dt>Last observation</dt><dd>2026-12-01 08:00:00 UTC</dd>", html=True)
        self.assertEqual(Observation.objects.filter(resource=resource).count(), 1)

    def test_each_source_has_its_own_last_complete_cycle(self):
        self.record_reference()
        self.source.enabled = False
        self.source.save(update_fields=("enabled",))
        other_source = self.company.sources.create(source=Source.WAYBACK, enabled=True)
        other_source.queries.create(
            kind=CompanyQuery.Kind.LITERAL, original_text="Other source query", enabled=True
        )
        empty_run = create_search_run(other_source.pk)
        self.apply_page(empty_run, PageCoverage.EMPTY, at=self.next_cycle)

        listing = self.client.get(self.list_url)

        self.assertContains(listing, "GrayHatWarfare (Disabled)")
        self.assertContains(listing, "Wayback Machine")
        self.assertEqual({
            entry["source"].source: entry["last_complete_at"]
            for entry in listing.context["source_coverage"]
        }, {Source.GRAYHATWARFARE: self.first_cycle, Source.WAYBACK: self.next_cycle})
