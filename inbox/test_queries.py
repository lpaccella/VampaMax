from dataclasses import replace
from datetime import timedelta
from uuid import UUID

from django.test import TestCase

from analysis.incremental import latest_version
from analysis.models import Assessment, AssessmentReview, ReviewState
from companies.models import Company, CompanyQuery
from content.models import ContentRequest, DownloadAttempt, PageDecision, PermissionEvent
from content.permissions import record_decision
from inbox.queries import inbox_resources, inbox_rows
from inbox.test_fixtures import create_assessment, create_inbox_scenario, make_reference, record_page
from inventory.models import Observation


class InboxQueryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.scenario = create_inbox_scenario()
        cls.company = cls.scenario.bruma
        cls.query = cls.scenario.h17_v2.observation.search_run_query.company_query
        cls.now = cls.scenario.clock()

    def row(self, resource):
        row, = inbox_rows(inbox_resources(self.company).filter(pk=resource.pk))
        return row

    def review(self, assessment, state, at):
        return AssessmentReview.objects.create(
            assessment=assessment, reviewer=self.scenario.review.reviewer, state=state,
            reviewed_at=at, reason="Checked the fictional publication context.",
        )

    def comparison(self, original, at, *, version=None):
        return Assessment.objects.create(
            resource=original.resource, observation=original.observation, provenance=original.provenance,
            evidence_version=version or original.evidence_version, assessed_at=at, automatic=False,
            model="fictional-comparison", prompt_version=original.prompt_version,
            input_policy_version=original.input_policy_version, result=original.result, coverage=original.coverage,
        )

    def test_company_boundary_includes_observations_assessments_reviews_and_requests(self):
        other = self.scenario.orla_h17
        self.review(other, ReviewState.CONFIRMED, self.now)
        request = ContentRequest.objects.create(
            company=self.scenario.orla, resource=other.resource, provenance=other.provenance,
            requested_at=self.now, reason="Check Orla's publication.",
        )
        bruma = inbox_rows(inbox_resources(self.company))
        orla, = inbox_rows(inbox_resources(self.scenario.orla))
        self.assertEqual(len(bruma), 4)
        local = next(row for row in bruma if row.resource.path == orla.resource.path)
        self.assertEqual(local.latest_observation.provenance.url, orla.latest_observation.provenance.url)
        self.assertNotEqual(local.latest_observation.provenance.pk, orla.latest_observation.provenance.pk)
        self.assertEqual(local.current_assessment, self.scenario.h17_v2)
        self.assertEqual(orla.current_assessment, other)
        self.assertEqual((local.review_state, orla.review_state), (ReviewState.PENDING, ReviewState.CONFIRMED))
        self.assertEqual(local.pending_request_ids, [])
        self.assertEqual(orla.pending_request_ids, [request.pk])
        self.assertEqual(inbox_rows(inbox_resources(Company.objects.create(name="Empty Orchard"))), [])

    def test_repeated_resource_keeps_its_assessment_and_both_discovery_queries(self):
        original = self.scenario.unchanged
        second = self.query.company_source.queries.create(
            kind=CompanyQuery.Kind.LITERAL, original_text="  Fictional second query  ", enabled=True,
        )
        reference = replace(make_reference("H-16", original.observation.modified_at),
                            url="https://mirror.example/H-16.pdf", provider_id="mirror")
        observed = record_page(second, [reference], self.now)["H-16"]
        row = self.row(original.resource)
        self.assertEqual(row.latest_observation, observed)
        self.assertEqual(row.latest_observation.provenance.provider_id, "mirror")
        self.assertEqual([item.search_run_query.original_text for item in row.observations],
                         [second.original_text, self.query.original_text])
        self.assertEqual(row.current_assessment, original)
        self.assertEqual(row.current_assessment.provenance, original.provenance)
        self.assertNotEqual(row.current_assessment.observation_id, row.latest_observation.pk)

    def test_initial_batch_version_can_be_identified_by_its_exact_observation(self):
        baseline = self.scenario.unchanged
        comparison = self.comparison(baseline, self.now, version="fictional-initial-version")
        row = self.row(baseline.resource)
        self.assertNotEqual(row.latest_observation.pk, comparison.observation_id)
        self.assertEqual(row.current_assessment, comparison)

    def test_incremental_comparison_with_different_evidence_is_not_the_current_assessment(self):
        current = self.scenario.h17_v2
        comparison = self.comparison(current, self.now, version="fictional-other-version")
        self.review(comparison, ReviewState.DISMISSED, self.now)
        row = self.row(current.resource)
        self.assertEqual(row.latest_assessment, comparison)
        self.assertEqual(row.current_assessment, current)
        self.assertEqual(row.review_state, ReviewState.PENDING)

    def test_late_comparison_and_review_of_v1_do_not_replace_unreviewed_v2(self):
        old = self.comparison(self.scenario.h17_v1, self.now)
        self.review(old, ReviewState.CONFIRMED, self.now)
        current = self.scenario.h17_v2
        row = self.row(current.resource)
        self.assertEqual(row.latest_assessment, old)
        self.assertEqual(row.current_assessment, current)
        self.assertEqual(row.resource.current_version, current.evidence_version)
        self.assertIsNone(row.latest_review)
        self.assertEqual(row.review_state, ReviewState.PENDING)

    def test_unassessed_change_shows_only_historical_assessment_even_after_a_repeat(self):
        prior = self.scenario.h17_v2
        self.review(prior, ReviewState.CONFIRMED, self.now)
        changed = replace(make_reference("H-17", self.now), size_bytes=330)
        record_page(self.query, [changed], self.now)
        repeat = record_page(self.query, [changed], self.now + timedelta(minutes=1))["H-17"]
        row = self.row(prior.resource)
        self.assertEqual(row.latest_observation, repeat)
        self.assertEqual(row.resource.current_version, latest_version(prior.resource_id).evidence_version)
        self.assertNotEqual(row.resource.current_version, prior.evidence_version)
        self.assertEqual(row.latest_assessment, prior)
        self.assertIsNone(row.current_assessment)
        self.assertIsNone(row.latest_review)
        self.assertIsNone(row.review_state)

    def test_unassessed_reference_keeps_pending_requests_in_time_then_pk_order(self):
        pending = self.scenario.pending_request
        second = ContentRequest.objects.create(
            company=self.company, resource=pending.resource, provenance=pending.provenance,
            requested_at=pending.requested_at, reason="Another fictional request.",
        )
        row = self.row(pending.resource)
        self.assertEqual(row.latest_observation, self.scenario.unassessed)
        self.assertIsNone(row.latest_assessment)
        self.assertIsNone(row.current_assessment)
        self.assertIsNone(row.review_state)
        self.assertEqual(row.pending_request_ids, [second.pk, pending.pk])
        record_decision(company_id=self.company.pk, request_id=second.pk,
                        action=PermissionEvent.Action.REJECT, decision_id=UUID(int=1))
        self.assertEqual(self.row(pending.resource).pending_request_ids, [pending.pk])
        self.assertFalse(pending.downloads.exists())
        self.assertFalse(pending.permission_events.exists())

    def test_only_outstanding_decisions_count_even_when_request_status_stays_pending(self):
        request = self.scenario.pending_request
        record_decision(company_id=self.company.pk, request_id=request.pk,
                        action=PermissionEvent.Action.ONCE, decision_id=UUID(int=2))
        self.assertEqual(self.row(request.resource).pending_request_ids, [])
        request.downloads.create(created_at=self.now, state=DownloadAttempt.State.WAITING, checkpoint=b"")
        self.assertEqual(self.row(request.resource).pending_request_ids, [request.pk])
        complete = request.downloads.create(
            created_at=self.now, state=DownloadAttempt.State.COMPLETE, checkpoint=b"",
        )
        self.assertEqual(self.row(request.resource).pending_request_ids, [])
        decision = PageDecision.objects.create(attempt=complete, counted_at=self.now, page_count=10, sha256="a" * 64)
        self.assertEqual(self.row(request.resource).pending_request_ids, [request.pk])
        decision.action = PageDecision.Action.DISCARD
        decision.decided_at = self.now
        decision.save()
        self.assertEqual(self.row(request.resource).pending_request_ids, [])

    def test_equal_times_use_pk_for_resources_observations_assessments_and_reviews(self):
        original = self.scenario.h18
        repeat = record_page(self.query, [make_reference("H-18", original.observation.modified_at)],
                             original.observation.observed_at)["H-18"]
        comparison = self.comparison(original, original.assessed_at)
        self.review(comparison, ReviewState.IN_REVIEW, self.now)
        last = self.review(comparison, ReviewState.DISMISSED, self.now)
        rows = inbox_rows(inbox_resources(self.company))
        ids = [row.resource.pk for row in rows]
        self.assertEqual(ids, sorted(ids))
        row = next(item for item in rows if item.resource == original.resource)
        self.assertEqual(row.latest_observation, repeat)
        self.assertEqual(row.current_assessment, comparison)
        self.assertEqual(row.latest_review, last)
        self.assertEqual(row.review_state, ReviewState.DISMISSED)

    def test_inconsistent_observation_cannot_import_another_company_query(self):
        local = self.scenario.h17_v2
        foreign = self.scenario.orla_h17.observation.search_run_query
        Observation.objects.filter(pk=local.observation_id).update(search_run_query=foreign)
        row = self.row(local.resource)
        self.assertEqual(row.latest_observation, self.scenario.h17_v1.observation)
        self.assertIsNone(row.current_assessment)
        self.assertEqual(row.latest_assessment, self.scenario.h17_v1)

    def test_request_with_foreign_provenance_is_not_a_company_permission(self):
        pending = self.scenario.pending_request
        ContentRequest.objects.filter(pk=pending.pk).update(provenance=self.scenario.orla_h17.provenance)
        self.assertEqual(self.row(pending.resource).pending_request_ids, [])

    def test_query_count_is_constant_for_two_and_twenty_fully_read_rows(self):
        extra = record_page(self.query, [make_reference(f"T-{i}", self.now) for i in range(16)], self.now)
        for observation in extra.values():
            assessment = create_assessment(observation, priority="medium", at=self.now)
            self.review(assessment, ReviewState.IN_REVIEW, self.now)
        for size in (2, 20):
            with self.subTest(size=size), self.assertNumQueries(4):
                rows = inbox_rows(inbox_resources(self.company)[:size])
                self.assertEqual(len(rows), size)
                self.assertEqual(len({row.resource.pk for row in rows}), size)
                for row in rows:
                    self.assertEqual(row.resource.company_source.company_id, self.company.pk)
                    self.assertEqual(row.latest_observation.search_run_query.effective_query, self.query.original_text)
                    self.assertTrue(row.latest_observation.provenance.provider_id)
                    if row.current_assessment:
                        self.assertTrue(row.current_assessment.result["priority"])
                        self.assertEqual(row.current_assessment.provenance.observation_id,
                                         row.current_assessment.observation.pk)
                        self.assertTrue(row.review_state)
                    if row.latest_review:
                        self.assertTrue(row.latest_review.reason)
                    self.assertEqual(bool(row.pending_request_ids), row.resource == self.scenario.unassessed.resource)
