from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

import httpx
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase

from analysis.incremental import latest_version, version_key
from analysis.models import (
    AnalysisJob, Assessment, AssessmentReview, BudgetPeriod, IncrementalVersion, ReviewState,
)
from content.models import ContentRequest
from inbox.test_fixtures import ScenarioClock, create_inbox_scenario
from inventory.changes import ChangeKind
from inventory.models import Observation, Resource
from notifications.test_fixtures import DeliveryTransport


class InboxScenarioTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.scenario = create_inbox_scenario()

    def test_assessments_trace_to_the_exact_observation_and_literal_query(self):
        scenario = self.scenario
        for expected, company in (
            (scenario.h17_v1, scenario.bruma), (scenario.h17_v2, scenario.bruma),
            (scenario.h18, scenario.bruma), (scenario.unchanged, scenario.bruma),
            (scenario.orla_h17, scenario.orla),
        ):
            with self.subTest(assessment=expected.pk):
                assessment = Assessment.objects.get(pk=expected.pk)
                observation = assessment.provenance.observation
                self.assertEqual(observation, assessment.observation)
                self.assertEqual(observation.resource, assessment.resource)
                self.assertEqual(assessment.evidence_version, version_key(observation))
                snapshot = observation.search_run_query
                self.assertEqual(snapshot.search_run.company_source, assessment.resource.company_source)
                self.assertEqual(snapshot.company_query.company_source.company, company)
                self.assertEqual((snapshot.original_text, snapshot.effective_query), (company.name, company.name))
                self.assertEqual(assessment.assessed_at.utcoffset(), timedelta(0))

    def test_matching_references_keep_company_specific_provenance_and_priority(self):
        scenario = self.scenario
        local, other = scenario.h17_v2, scenario.orla_h17
        self.assertEqual((scenario.bruma.name, scenario.orla.name), ("Bruma Nácar", "Orla Junco"))
        self.assertEqual(local.provenance.url, other.provenance.url)
        self.assertEqual(local.provenance.provider_id, other.provenance.provider_id)
        self.assertNotEqual(local.provenance_id, other.provenance_id)
        resources = Resource.objects.filter(storage_type="aws", bucket="fictional", path="H-17.pdf")
        self.assertCountEqual(resources.values_list("company_source__company_id", "pk"), [
            (scenario.bruma.pk, local.resource_id), (scenario.orla.pk, other.resource_id),
        ])
        self.assertEqual((local.result["priority"], other.result["priority"]), ("high", "low"))
        self.assertFalse(other.resource.assessments.filter(reviews__isnull=False).exists())
        with self.assertRaises(ValidationError):
            ContentRequest.objects.create(
                company=scenario.bruma, resource=local.resource, provenance=other.provenance,
                reason="Mismatched fictional provenance.",
            )

    def test_h17_change_preserves_only_the_first_versions_review(self):
        scenario = self.scenario
        first, current = Assessment.objects.filter(resource=scenario.h17_v2.resource).order_by("assessed_at")
        self.assertEqual((first, current), (scenario.h17_v1, scenario.h17_v2))
        self.assertNotEqual(first.evidence_version, current.evidence_version)
        self.assertEqual(current.observation.resource_change.kind, ChangeKind.RELEVANT_CHANGE)
        self.assertEqual(latest_version(current.resource_id).evidence_version, current.evidence_version)
        self.assertEqual(AssessmentReview.objects.get().assessment, first)
        self.assertEqual(first.review_state, ReviewState.IN_REVIEW)
        self.assertEqual(current.review_state, ReviewState.PENDING)
        self.assertFalse(current.reviews.exists())
        self.assertEqual((current.result["priority"], current.result["confidence"]), ("high", "low"))

    def test_h18_is_below_threshold_and_repeated_h16_keeps_one_assessment(self):
        scenario = self.scenario
        self.assertEqual(scenario.h18.observation.resource_change.kind, ChangeKind.NEW)
        self.assertEqual((scenario.h18.result["priority"], scenario.h18.result["confidence"]), ("medium", "high"))
        stable = scenario.unchanged.resource
        previous, repeated = stable.observations.order_by("observed_at")
        self.assertLess(previous.observed_at, repeated.observed_at)
        self.assertEqual(repeated.resource_change.kind, ChangeKind.REPEAT)
        self.assertEqual(version_key(previous), version_key(repeated))
        self.assertEqual(stable.assessments.get(), scenario.unchanged)
        self.assertIsNone(stable.last_relevant_change_at)

    def test_bruma_has_exactly_two_assessed_incremental_changes(self):
        scenario = self.scenario
        versions = IncrementalVersion.objects.filter(
            resource__company_source__company=scenario.bruma, incremental=True,
        )
        self.assertCountEqual(
            versions.filter(observation__assessments__automatic=True).values_list("observation__name", flat=True),
            ["H-17", "H-18"],
        )
        self.assertEqual(versions.get(observation__assessments__isnull=True).observation, scenario.unassessed)

    def test_unassessed_reference_has_a_pending_request_without_download_or_dispatch(self):
        scenario = self.scenario
        observation = Observation.objects.get(pk=scenario.unassessed.pk)
        request = ContentRequest.objects.get()
        self.assertEqual(request, scenario.pending_request)
        self.assertEqual(request.company, scenario.bruma)
        self.assertEqual(request.resource, observation.resource)
        self.assertEqual(request.provenance, observation.provenance)
        self.assertEqual(request.status, ContentRequest.Status.PENDING)
        self.assertFalse(request.permission_events.exists())
        self.assertFalse(request.downloads.exists())
        self.assertFalse(observation.resource.assessments.exists())
        self.assertFalse(AnalysisJob.objects.exists())

    def test_installation_starts_with_ten_available_and_no_usage(self):
        period = BudgetPeriod.objects.get(budget__scope="installation", month=date(2026, 12, 1))
        self.assertEqual(period, self.scenario.period)
        self.assertEqual(period.budget.limit_usd, Decimal("10"))
        self.assertEqual(period.available_usd(), Decimal("10"))
        totals = period.ledger_totals()
        self.assertEqual((totals.reserved_usd, totals.consumed_usd), (0, 0))


class ScenarioTimelineTests(TestCase):
    def test_injected_clock_dates_the_history_and_opens_the_utc_budget_month(self):
        # July in Paris, still June in the installation's UTC ledger.
        clock = ScenarioClock(datetime(2027, 7, 1, 1, tzinfo=ZoneInfo("Europe/Paris")))
        scenario = create_inbox_scenario(clock=clock)
        self.assertEqual(scenario.period.month, date(2027, 6, 1))
        self.assertEqual(scenario.h18.assessed_at, clock())
        self.assertEqual(scenario.pending_request.requested_at, clock() - timedelta(minutes=3))
        for version in IncrementalVersion.objects.select_related("observation__search_run_query__search_run"):
            with self.subTest(version=version.pk):
                observation = version.observation
                self.assertEqual(observation.search_run_query.search_run.created_at, observation.observed_at)
                self.assertEqual(version.created_at, observation.observed_at)
        review = AssessmentReview.objects.select_related("reviewer").get(pk=scenario.review.pk)
        self.assertEqual(review.reviewer.date_joined, clock() - timedelta(days=1))
        self.assertLessEqual(review.reviewer.date_joined, review.reviewed_at)
        scenario.clock.advance(timedelta(hours=2))
        scenario.h18.refresh_from_db()
        self.assertEqual(scenario.h18.assessed_at, datetime(2027, 6, 30, 23, tzinfo=UTC))


class ScenarioClockTests(SimpleTestCase):
    def test_clock_reaches_paris_cutoff_without_changing_other_clocks(self):
        clock = ScenarioClock()
        self.assertEqual(clock(), datetime(2026, 12, 20, 16, 45, tzinfo=UTC))
        clock.advance(timedelta(minutes=15))
        self.assertEqual(clock().astimezone(ZoneInfo("Europe/Paris")).hour, 18)
        independent = ScenarioClock()
        self.assertEqual(independent(), clock() - timedelta(minutes=15))

    def test_clock_normalizes_offsets_and_rejects_naive_instants(self):
        clock = ScenarioClock(datetime(2027, 1, 1, 1, tzinfo=timezone(timedelta(hours=2))))
        self.assertEqual(clock(), datetime(2026, 12, 31, 23, tzinfo=UTC))
        self.assertIs(clock().tzinfo, UTC)
        with self.assertRaises(ValueError):
            ScenarioClock(datetime(2027, 1, 1))


class DeliveryTransportTests(SimpleTestCase):
    def test_acceptance_returns_a_receipt_and_counts_each_request(self):
        transport = DeliveryTransport()
        with (
            patch("socket.getaddrinfo", side_effect=AssertionError("Unexpected DNS lookup")),
            patch("socket.socket.connect", side_effect=AssertionError("Unexpected network")),
            httpx.Client(transport=transport, trust_env=False) as client,
        ):
            for number in (1, 2):
                response = client.post("https://delivery.example/sendMessage")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {"ok": True, "result": {"message_id": number}})
                self.assertEqual(transport.attempts, number)

    def test_lost_response_counts_one_submission_without_a_retry(self):
        transport = DeliveryTransport(lose_next_response=True)
        with (
            patch("socket.getaddrinfo", side_effect=AssertionError("Unexpected DNS lookup")),
            patch("socket.socket.connect", side_effect=AssertionError("Unexpected network")),
            httpx.Client(transport=transport, trust_env=False) as client,
        ):
            with self.assertRaises(httpx.ReadTimeout):
                client.post("https://delivery.example/sendMessage", json={"event": "N-17"})
            self.assertEqual(transport.attempts, 1)
            self.assertFalse(transport.lose_next_response)
            # A different submission can still receive its own receipt.
            response = client.post("https://delivery.example/sendMessage", json={"event": "N-18"})
            self.assertEqual(response.json()["result"]["message_id"], 2)
            self.assertEqual(transport.attempts, 2)
