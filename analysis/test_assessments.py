from copy import deepcopy
from datetime import UTC, datetime, timedelta, timezone

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.test import SimpleTestCase, TestCase

from analysis.models import Assessment, AssessmentReview, ReviewState
from analysis.schema import (
    ASSESSMENT_SCHEMA_VERSION, assessment_json_schema, validate_assessment, validate_coverage,
)
from analysis.test_batches import BatchFixtures
from companies.models import Company, Source
from content.models import ContentRequest, DownloadAttempt
from inventory.models import Observation, Provenance


AT = datetime(2026, 12, 19, 12, tzinfo=UTC)


def result(**changes):
    value = {
        "category": "confidentiality_marking",
        "description": "An indexed reference carries a confidential label without publication context.",
        "priority": "high", "confidence": "low",
        "relationship_evidence": ["A company name is mentioned; ownership is unconfirmed."],
        "risk_evidence": ["An indexed metadata label indicates restricted handling."],
        "uncertainties": ["The publication context and present availability are unknown."],
        "proposed_review": ["Check attribution and whether publication was intentional."],
    }
    value.update(changes)
    return value


def indexed_coverage():
    return {
        "basis": "indexed_metadata", "page_count": None, "pages_read": None,
        "partial": False, "details_truncated": False, "pages": [], "limits": [],
        "limitations": ["Only indexed metadata was reviewed; document content was not read."],
    }


def content_coverage():
    return {
        "basis": "content", "page_count": 3, "pages_read": 2,
        "partial": True, "details_truncated": False,
        "pages": [
            {"number": 1, "method": "native", "quality": None, "cause": "read"},
            {"number": 2, "method": "ocr", "quality": "low", "cause": "truncated"},
            {"number": 3, "method": None, "quality": None, "cause": "limit_reached"},
        ],
        "limits": ["characters"],
        "limitations": ["Text limit reached; page 2 has low OCR confidence and page 3 was skipped."],
    }


class AssessmentSchemaTests(SimpleTestCase):
    def test_closed_contract_has_all_required_fields_and_no_confirmation_or_review_state(self):
        schema = assessment_json_schema()
        self.assertFalse(schema["additionalProperties"])
        self.assertCountEqual(schema["required"], result())
        self.assertNotIn("state", schema["properties"])
        self.assertNotIn("confirmed", schema["properties"])
        schema["properties"].clear()
        self.assertEqual(len(assessment_json_schema()["properties"]), 8)
        validate_assessment(result())

    def test_missing_extra_fields_wrong_types_and_unknown_choices_are_rejected(self):
        for field in result():
            with self.subTest(missing=field), self.assertRaises(ValidationError):
                value = result()
                del value[field]
                validate_assessment(value)
        for value in (
            result(state="confirmed"), result(confirmed=True), result(document_text="Fictional marker"),
            result(category="unknown"), result(priority="urgent"), result(confidence=0.9),
            result(confidence="confirmed"), result(description=" "), result(description="x" * 1501),
            result(uncertainties="unknown"), result(risk_evidence=[{"secret": "Fictional marker"}]),
            result(proposed_review=["x"] * 11), result(relationship_evidence=["x" * 501]),
        ):
            with self.subTest(fields=tuple(value)), self.assertRaises(ValidationError):
                validate_assessment(value)

    def test_validation_errors_do_not_echo_supplied_prose_or_unknown_fields(self):
        for value in (result(description="Fictional private marker " * 100),
                      result(**{"Fictional private marker": "Fictional private marker"})):
            with self.assertRaises(ValidationError) as caught:
                validate_assessment(value)
            self.assertNotIn("Fictional private marker", str(caught.exception))

    def test_valid_indexed_and_partial_native_ocr_coverage_retain_limitations(self):
        validate_coverage(indexed_coverage())
        validate_coverage(content_coverage())
        abbreviated = content_coverage()
        abbreviated.update(pages=abbreviated["pages"][:1], details_truncated=True)
        validate_coverage(abbreviated)

    def test_coverage_rejects_text_extra_fields_false_completeness_and_inconsistent_counts(self):
        changes = (
            {"page_count": True}, {"pages_read": 4}, {"pages_read": None}, {"partial": False},
            {"limitations": []}, {"limits": ["characters", "characters"]},
            {"limits": ["unbounded"]}, {"pages_read": 1}, {"raw_text": "Fictional marker"},
        )
        for change in changes:
            with self.subTest(fields=tuple(change)), self.assertRaises(ValidationError):
                validate_coverage({**content_coverage(), **change})
        for change in ({"number": 4}, {"number": 2}, {"method": None},
                       {"method": "execute"}, {"quality": "perfect"}, {"text": "Fictional marker"}):
            value = content_coverage()
            value["pages"][0].update(change)
            with self.subTest(page_fields=tuple(change)), self.assertRaises(ValidationError):
                validate_coverage(value)
        for change in ({"pages_read": 1}, {"page_count": 1}, {"limitations": []}):
            with self.subTest(indexed=tuple(change)), self.assertRaises(ValidationError):
                validate_coverage({**indexed_coverage(), **change})


class AssessmentTests(BatchFixtures, TestCase):
    def setUp(self):
        super().setUp()
        self.owner = get_user_model().objects.create_user(username="fictional-owner")
        self.observation = Observation.objects.get(pk=self.items[0].observation_id)
        self.provenance = self.observation.provenance
        self.resource = self.observation.resource

    def assessment(self, **changes):
        terms = dict(
            resource=self.resource, observation=self.observation, provenance=self.provenance,
            evidence_version="v1", model="Fictional model", prompt_version="prompt-1",
            input_policy_version="input-policy-1", assessed_at=AT,
            result=result(), coverage=indexed_coverage(),
        )
        terms.update(changes)
        return Assessment.objects.create(**terms)

    def review(self, assessment, **changes):
        terms = dict(assessment=assessment, reviewer=self.owner, state=ReviewState.IN_REVIEW,
                     reason="Publication context needs a human check.", reviewed_at=AT + timedelta(minutes=1))
        terms.update(changes)
        return AssessmentReview.objects.create(**terms)

    def test_a06_v2_starts_pending_and_preserves_v1_assessment_and_human_decision(self):
        before = self.effects()
        first = self.assessment()
        review = self.review(first, state=ReviewState.CONFIRMED,
                             reason="Fictional owner verified attribution and unintended publication.")
        snapshot = deepcopy(first.result)
        # A later inventory observation provides new evidence, not an update to v1.
        query = self.observation.search_run_query.company_query
        run = self.source.search_runs.create(status="completed")
        run_query = run.queries.create(company_query=query, kind=query.kind,
                                       original_text="fictional", effective_query="fictional")
        observation = self.resource.observations.create(
            search_run_query=run_query, observed_at=AT + timedelta(hours=1),
            name="Fictional changed indexed reference",
        )
        provenance = Provenance.objects.create(observation=observation)
        second = self.assessment(
            observation=observation, provenance=provenance, evidence_version="v2",
            assessed_at=AT + timedelta(hours=1), model="Fictional model revision",
            prompt_version="prompt-2", result=result(description="Changed indexed evidence requires fresh review."),
        )
        first.refresh_from_db()
        self.assertEqual(first.result, snapshot)
        self.assertEqual(first.review_state, ReviewState.CONFIRMED)
        self.assertTrue(first.is_confirmed)
        self.assertEqual(first.reviews.get().pk, review.pk)
        self.assertEqual(second.review_state, ReviewState.PENDING)
        self.assertFalse(second.is_confirmed)
        self.assertFalse(second.reviews.exists())
        self.assertEqual(list(self.resource.assessments.values_list("evidence_version", flat=True)), ["v1", "v2"])
        self.assertEqual(second.provenance.observation_id, observation.pk)
        self.assertEqual(second.schema_version, ASSESSMENT_SCHEMA_VERSION)
        self.assertEqual(second.input_policy_version, "input-policy-1")
        self.assertEqual(second.assessed_at.utcoffset().total_seconds(), 0)
        # The inventory insertion above is the only resource/observation effect.
        self.assertEqual(self.effects(), (before[0], before[1] + 1, *before[2:]))

    def test_a20_confidential_label_and_intentionally_public_contract_are_distinct(self):
        marked = self.assessment()
        contract_observation = Observation.objects.get(pk=self.items[1].observation_id)
        public = self.assessment(
            resource=contract_observation.resource, observation=contract_observation,
            provenance=contract_observation.provenance,
            result=result(
                category="contracts_commercial_information", priority="low", confidence="high",
                description="A fictional contract is indexed as an intentional public-register publication.",
                relationship_evidence=["Indexed registry metadata identifies the fictional company as a party."],
                risk_evidence=[], uncertainties=["Current publication authorization needs owner confirmation."],
                proposed_review=["Verify the registry publication basis before deciding."],
            ),
        )
        self.assertEqual(marked.result["category"], "confidentiality_marking")
        self.assertEqual((marked.result["priority"], marked.result["confidence"]), ("high", "low"))
        self.assertEqual((public.result["priority"], public.result["confidence"]), ("low", "high"))
        for assessment in (marked, public):
            self.assertEqual(assessment.review_state, ReviewState.PENDING)
            self.assertFalse(assessment.is_confirmed)
        self.review(marked)
        self.review(public, state=ReviewState.FALSE_POSITIVE,
                    reason="The owner verified this contract was intentionally published in the registry.")
        self.assertEqual(marked.review_state, ReviewState.IN_REVIEW)
        self.assertEqual(public.review_state, ReviewState.FALSE_POSITIVE)
        self.assertFalse(marked.is_confirmed)
        self.assertFalse(public.is_confirmed)
        self.review(marked, state=ReviewState.CONFIRMED,
                    reason="The owner separately verified unintended publication and attribution.",
                    reviewed_at=AT + timedelta(minutes=2))
        self.assertTrue(marked.is_confirmed)
        self.assertFalse(public.is_confirmed)
        self.assertEqual(list(marked.reviews.values_list("state", flat=True)), ["in_review", "confirmed"])

    def test_automatic_version_is_unique_even_if_model_or_prompt_changes_and_manual_comparison_is_retained(self):
        first = self.assessment()
        with self.assertRaises(ValidationError):
            self.assessment(model="Another fictional model", prompt_version="prompt-2")
        duplicate = Assessment.objects.get(pk=first.pk)
        duplicate.pk = None
        duplicate._state.adding = True
        with self.assertRaises(IntegrityError), transaction.atomic():
            Assessment.objects.bulk_create([duplicate])
        comparison = self.assessment(automatic=False, model="Another fictional model")
        self.assertNotEqual(first.pk, comparison.pk)
        self.assertEqual(comparison.review_state, ReviewState.PENDING)
        self.assertEqual(Assessment.objects.count(), 2)

    def test_old_review_submitted_after_v2_targets_v1_and_review_history_is_preserved(self):
        first = self.assessment()
        second = self.assessment(evidence_version="v2", assessed_at=AT + timedelta(seconds=1))
        self.review(first, state=ReviewState.DISMISSED, reason="Fictional evidence was not sufficient.")
        self.review(first, state=ReviewState.IN_REVIEW, reason="Owner reopened this exact earlier assessment.",
                    reviewed_at=AT + timedelta(minutes=2))
        self.assertEqual(first.review_state, ReviewState.IN_REVIEW)
        self.assertEqual(first.reviews.count(), 2)
        self.assertEqual(second.review_state, ReviewState.PENDING)
        self.assertFalse(second.reviews.exists())

    def test_assessments_and_reviews_cannot_be_overwritten_and_references_are_protected(self):
        assessment = self.assessment()
        review = self.review(assessment)
        for record in (assessment, review):
            with self.subTest(model=type(record)), self.assertRaises(ValidationError):
                record.save()
        for record in (assessment, self.provenance, self.observation, self.resource, self.owner):
            with self.subTest(model=type(record)), self.assertRaises(ProtectedError):
                record.delete()

    def test_every_human_decision_requires_reason_active_owner_and_aware_timestamp(self):
        assessment = self.assessment()
        for changes in (
            {"reason": ""}, {"reason": "  "}, {"state": "automatic"}, {"reviewer": None},
            {"reviewed_at": AT.replace(tzinfo=None)}, {"reviewed_at": AT - timedelta(seconds=1)},
        ):
            with self.subTest(fields=tuple(changes)), self.assertRaises(ValidationError):
                self.review(assessment, **changes)
        self.owner.is_active = False
        self.owner.save(update_fields=["is_active"])
        with self.assertRaises(ValidationError):
            self.review(assessment, state=ReviewState.CONFIRMED)
        self.assertFalse(assessment.is_confirmed)
        self.assertFalse(assessment.reviews.exists())

    def test_database_guards_review_state_reason_and_reviewer(self):
        assessment = self.assessment()
        for changes in ({"state": "automatic"}, {"reason": ""}, {"reviewer_id": None}):
            terms = dict(assessment=assessment, reviewer_id=self.owner.pk, state="confirmed",
                         reason="Fictional human confirmation", reviewed_at=AT)
            terms.update(changes)
            with self.subTest(fields=tuple(changes)), self.assertRaises(IntegrityError), transaction.atomic():
                AssessmentReview.objects.bulk_create([AssessmentReview(**terms)])
        self.assertFalse(assessment.is_confirmed)

    def test_cross_company_and_cross_observation_provenance_are_rejected(self):
        other = Company.objects.create(name="Fictional Grove")
        _, items = self.inventory(other, Source.GITHUB)
        foreign = Observation.objects.get(pk=items[0].observation_id)
        for changes in (
            {"resource": foreign.resource}, {"observation": foreign}, {"provenance": foreign.provenance},
            {"provenance": Observation.objects.get(pk=self.items[1].observation_id).provenance},
        ):
            with self.subTest(fields=tuple(changes)), self.assertRaises(ValidationError):
                self.assessment(**changes)
        self.assertFalse(Assessment.objects.exists())

    def test_inconsistent_inventory_source_is_not_accepted_as_assessment_provenance(self):
        other_source, _ = self.inventory(self.company, Source.GITLAB)
        Observation.objects.filter(pk=self.observation.pk).update(
            search_run_query=other_source.search_runs.first().queries.first(),
        )
        with self.assertRaises(ValidationError):
            self.assessment()

    def test_content_assessment_freezes_native_ocr_coverage_and_exact_attempt_identity(self):
        request = ContentRequest.objects.create(company=self.company, resource=self.resource,
                                               provenance=self.provenance, reason="Fictional content review")
        attempt = DownloadAttempt.objects.create(request=request, state="complete", checkpoint=b"fictional")
        coverage = content_coverage()
        assessment = self.assessment(content_attempt=attempt, content_sha256="a" * 64, coverage=coverage)
        coverage["pages"].clear()
        assessment.refresh_from_db()
        self.assertEqual(assessment.coverage, content_coverage())
        self.assertEqual(assessment.content_attempt_id, attempt.pk)
        self.assertEqual(assessment.content_sha256, "a" * 64)
        self.assertFalse(assessment.is_confirmed)
        for changes in (
            {"content_attempt": None}, {"content_sha256": ""}, {"content_sha256": "invalid"},
            {"coverage": indexed_coverage()},
        ):
            terms = dict(automatic=False, content_attempt=attempt, content_sha256="a" * 64,
                         coverage=content_coverage())
            terms.update(changes)
            with self.subTest(fields=tuple(changes)), self.assertRaises(ValidationError):
                self.assessment(**terms)
        foreign_request = ContentRequest.objects.get(resource_id=self.items[2].resource_id)
        foreign_attempt = DownloadAttempt.objects.create(request=foreign_request, checkpoint=b"fictional")
        with self.assertRaises(ValidationError):
            self.assessment(automatic=False, content_attempt=foreign_attempt,
                            content_sha256="a" * 64, coverage=content_coverage())

    def test_invalid_result_versions_model_and_naive_time_cannot_be_persisted(self):
        for changes in (
            {"result": result(state="confirmed")}, {"result": result(priority="unknown")},
            {"schema_version": "future-schema"}, {"prompt_version": "contains spaces"},
            {"evidence_version": ""}, {"input_policy_version": ""}, {"model": " "},
            {"assessed_at": AT.replace(tzinfo=None)}, {"coverage": {"raw_text": "Fictional marker"}},
        ):
            with self.subTest(fields=tuple(changes)), self.assertRaises(ValidationError):
                self.assessment(**changes)
        self.assertFalse(Assessment.objects.exists())

    def test_non_utc_aware_times_are_normalized_to_utc(self):
        offset = AT.astimezone(timezone(timedelta(hours=3)))
        assessment = self.assessment(assessed_at=offset)
        review = self.review(assessment, reviewed_at=offset + timedelta(minutes=1))
        self.assertEqual(assessment.assessed_at, AT)
        self.assertEqual(assessment.assessed_at.utcoffset(), timedelta(0))
        self.assertEqual(review.reviewed_at.utcoffset(), timedelta(0))
