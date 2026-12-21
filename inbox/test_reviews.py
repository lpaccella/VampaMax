from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from queue import Queue
from time import monotonic, sleep
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, connections, transaction
from django.db.models.signals import post_save
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from analysis.models import Assessment, AssessmentReview, ReviewState
from inbox.queries import inbox_resources, inbox_rows
from inbox.reviews import ReviewConflict, record_review
from inbox.test_fixtures import ScenarioClock, create_inbox_scenario
from inventory.models import Observation


def scenario_in_the_past():
    return create_inbox_scenario(clock=ScenarioClock(timezone.now() - timedelta(days=1)))


def decision(scenario, assessment, **changes):
    terms = dict(
        reviewer=scenario.review.reviewer, company_id=scenario.bruma.pk,
        resource_id=assessment.resource_id, assessment_id=assessment.pk,
        expected_review_id=None, state=ReviewState.IN_REVIEW,
        reason="Check publication consent with the fictional publisher.",
    )
    return {**terms, **changes}


class ReviewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.scenario = scenario_in_the_past()
        cls.current = cls.scenario.h17_v2
        cls.terms = decision(cls.scenario, cls.current)

    def submit(self, **changes):
        return record_review(**{**self.terms, **changes})

    def test_invalid_reasons_are_neither_saved_nor_echoed(self):
        marker = "FictionalPrivateMarker"
        for reason in (None, False, 42, "", " \t\n", "\u200b", "a" * 1501, "Invalid\x00text",
                       f"Password: {marker}", f"Bearer {marker}", f"api_key={marker}"):
            with self.subTest(kind=type(reason)), self.assertRaises(ValidationError) as caught:
                self.submit(reason=reason)
            self.assertNotIn(marker, str(caught.exception))
        self.assertFalse(self.current.reviews.exists())

    def test_owner_reason_is_kept_verbatim_at_the_model_limit(self):
        reason = "Review notes.  " * 100
        self.assertEqual(len(reason), 1500)
        review = self.submit(reason=reason)
        review.refresh_from_db()
        self.assertEqual(review.reason, reason)

    def test_only_the_active_authenticated_persisted_owner_can_decide(self):
        owner = self.terms["reviewer"]
        user_model = get_user_model()
        for reviewer in (None, AnonymousUser(), owner.pk, user_model(pk=owner.pk, username="unsaved")):
            with self.subTest(kind=type(reviewer)), self.assertRaises(PermissionDenied):
                self.submit(reviewer=reviewer)
        user_model.objects.filter(pk=owner.pk).update(is_active=False)
        with self.assertRaises(PermissionDenied):
            self.submit()  # The request still has the old account snapshot.
        owner.refresh_from_db()
        with self.assertRaises(PermissionDenied):
            self.submit()
        self.assertFalse(self.current.reviews.exists())

    def test_a_second_account_cannot_claim_ownership(self):
        other = get_user_model().objects.create_user(username="fictional-other")
        with self.assertRaises(PermissionDenied):
            self.submit(reviewer=other)
        self.assertFalse(self.current.reviews.exists())

    def test_all_d7_02_transitions_including_reopening_and_repeated_states(self):
        allowed = {
            "pending": {"in_review", "confirmed", "false_positive", "dismissed"},
            "in_review": {"confirmed", "false_positive", "dismissed"},
            "confirmed": {"resolved", "in_review"},
            "false_positive": {"in_review"},
            "dismissed": {"in_review"},
            "resolved": {"in_review"},
        }
        evidence = "The publisher verified withdrawal in the fictional access register."
        self.assertCountEqual(allowed, ReviewState.values)
        for initial, targets in allowed.items():
            with transaction.atomic():
                previous = None
                if initial == "resolved":
                    previous = self.submit(state="confirmed").pk
                if initial != "pending":
                    previous = self.submit(state=initial, expected_review_id=previous, reason=evidence).pk
                for target in [*ReviewState.values, "unknown", None]:
                    with self.subTest(initial=initial, target=target), transaction.atomic():
                        terms = dict(state=target, reason=evidence, expected_review_id=previous)
                        if target in targets:
                            review = self.submit(**terms)
                            self.assertEqual(self.current.review_state, target)
                            self.assertEqual(review.reason, evidence)
                        else:
                            with self.assertRaises(ValidationError):
                                self.submit(**terms)
                            self.assertEqual(self.current.review_state, initial)
                        transaction.set_rollback(True)
                transaction.set_rollback(True)

    def test_resolution_requires_a_reason_and_preserves_the_original_confirmation(self):
        first = self.submit(state="confirmed", reason="The owner verified unintended publication.")
        with self.assertRaisesMessage(ValidationError, "evidence"):
            self.submit(state="resolved", expected_review_id=first.pk, reason="  ")
        evidence = "The publisher verified that public access was revoked."
        last = self.submit(state="resolved", expected_review_id=first.pk, reason=evidence)
        self.assertEqual(list(self.current.reviews.all()), [first, last])
        first.state = ReviewState.DISMISSED
        with self.assertRaises(ValidationError):
            first.save()
        first.refresh_from_db()
        self.assertEqual(first.state, ReviewState.CONFIRMED)
        self.assertEqual(last.reviewer_id, self.scenario.review.reviewer_id)
        self.assertEqual(last.reviewed_at.utcoffset(), timedelta(0))
        self.assertGreaterEqual(last.reviewed_at, first.reviewed_at)

    def test_history_uses_time_then_pk_and_detects_stale_forms_even_after_reopening(self):
        at = timezone.now()
        with patch("inbox.reviews.timezone.now", return_value=at):
            first = self.submit()
            second = self.submit(state="dismissed", expected_review_id=first.pk)
            reopened = self.submit(expected_review_id=second.pk)
        for stale in (None, first.pk, second.pk):
            with self.subTest(stale=stale), self.assertRaises(ReviewConflict):
                self.submit(state="confirmed", expected_review_id=stale)
        with patch("inbox.reviews.timezone.now", return_value=at - timedelta(seconds=1)):
            with self.assertRaises(ReviewConflict):
                self.submit(state="confirmed", expected_review_id=reopened.pk)
        self.assertEqual(list(self.current.reviews.all()), [first, second, reopened])
        self.assertEqual(self.current.review_state, ReviewState.IN_REVIEW)

    def test_historical_review_never_decides_for_the_new_version(self):
        earlier = self.scenario.h17_v1
        previous = self.scenario.review
        terms = decision(self.scenario, earlier, expected_review_id=previous.pk, state="false_positive",
                         reason="The owner verified intentional publication of the earlier contract.")
        review = record_review(**terms)
        with self.assertRaises(ReviewConflict):
            record_review(**terms)
        with self.assertRaises(ReviewConflict):
            self.submit(expected_review_id=previous.pk)
        self.assertEqual(list(earlier.reviews.all()), [previous, review])
        self.assertEqual(earlier.review_state, ReviewState.FALSE_POSITIVE)
        row, = inbox_rows(inbox_resources(self.scenario.bruma).filter(pk=earlier.resource_id))
        self.assertEqual(row.current_assessment, self.current)
        self.assertEqual(row.review_state, ReviewState.PENDING)
        self.assertFalse(self.current.reviews.exists())

    def test_crossed_company_resource_and_assessment_ids_are_rejected(self):
        other = self.scenario.orla_h17
        for changes in (
            {"company_id": self.scenario.orla.pk},
            {"resource_id": self.scenario.h18.resource_id},
            {"assessment_id": self.scenario.h18.pk},
            {"resource_id": other.resource_id, "assessment_id": other.pk},
            {"resource_id": self.scenario.unassessed.resource_id},
        ):
            with self.subTest(changes=changes), self.assertRaises(Assessment.DoesNotExist):
                self.submit(**changes)
        self.assertEqual(AssessmentReview.objects.get(), self.scenario.review)

    def test_comparisons_of_the_same_evidence_have_separate_histories(self):
        original = self.current
        comparison = Assessment.objects.create(
            resource=original.resource, observation=original.observation, provenance=original.provenance,
            evidence_version=original.evidence_version, automatic=False, model="fictional-comparison",
            prompt_version=original.prompt_version, input_policy_version=original.input_policy_version,
            result=original.result, coverage=original.coverage,
        )
        review = self.submit(assessment_id=comparison.pk)
        with self.assertRaises(ReviewConflict):
            self.submit(state="confirmed", expected_review_id=review.pk)
        self.assertEqual(comparison.reviews.get(), review)
        self.assertFalse(original.reviews.exists())

    def test_foreign_inventory_provenance_cannot_be_reviewed(self):
        Observation.objects.filter(pk=self.current.observation_id).update(
            search_run_query=self.scenario.orla_h17.observation.search_run_query,
        )
        with self.assertRaises(Assessment.DoesNotExist):
            self.submit()
        self.assertFalse(self.current.reviews.exists())

    def test_ids_cannot_be_coerced_to_other_records(self):
        for key in ("company_id", "resource_id", "assessment_id", "expected_review_id"):
            with self.subTest(key=key), self.assertRaises(ValidationError):
                self.submit(**{key: True})
        self.assertFalse(self.current.reviews.exists())

    def test_failure_after_insert_rolls_back_the_service_transaction(self):
        def fail_after_insert(**kwargs):
            raise RuntimeError("Fictional failure after insert")

        post_save.connect(fail_after_insert, sender=AssessmentReview)
        try:
            with self.assertRaisesMessage(RuntimeError, "Fictional failure"):
                self.submit()
        finally:
            post_save.disconnect(fail_after_insert, sender=AssessmentReview)
        self.assertFalse(self.current.reviews.exists())
        self.assertEqual(self.submit().state, ReviewState.IN_REVIEW)


class ReviewRaceTests(TransactionTestCase):
    def setUp(self):
        self.scenario = scenario_in_the_past()

    def compete(self, terms, ready):
        # This thread owns a separate Django connection. Read what the second
        # form sees while the first decision is still uncommitted.
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET lock_timeout = '10s'")
                cursor.execute("SET statement_timeout = '15s'")
                cursor.execute("SELECT pg_backend_pid()")
                pid = cursor.fetchone()[0]
            latest = AssessmentReview.objects.filter(
                assessment_id=terms["assessment_id"],
            ).order_by("-reviewed_at", "-pk").values_list("pk", flat=True).first()
            ready.put((pid, latest))
            return record_review(**{**terms, "expected_review_id": latest})
        finally:
            connections.close_all()

    def assert_blocked_by_first_decision(self, pid):
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_backend_pid()")
            first_pid = cursor.fetchone()[0]
            self.assertNotEqual(first_pid, pid)
            deadline = monotonic() + 5
            while monotonic() < deadline:
                cursor.execute("SELECT pg_blocking_pids(%s)", [pid])
                if first_pid in cursor.fetchone()[0]:
                    return
                sleep(0.01)
        self.fail("The second session did not wait for the first decision.")

    def race(self, assessment, expected, *, rollback):
        first = decision(self.scenario, assessment, state="confirmed", expected_review_id=expected,
                         reason="The owner confirmed unintended publication.")
        second = decision(self.scenario, assessment, state="false_positive",
                          reason="The register lists an intentional publication.")
        ready = Queue()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                inserted = record_review(**first)
                competitor = pool.submit(self.compete, second, ready)
                pid, visible = ready.get(timeout=5)
                self.assertEqual(visible, expected)
                self.assert_blocked_by_first_decision(pid)
                if rollback:
                    transaction.set_rollback(True)
            if rollback:
                winner = competitor.result(timeout=15)
                self.assertFalse(AssessmentReview.objects.filter(pk=inserted.pk).exists())
                self.assertEqual(winner.state, ReviewState.FALSE_POSITIVE)
            else:
                with self.assertRaises(ReviewConflict):
                    competitor.result(timeout=15)
                winner = inserted
        self.assertEqual(assessment.review_state, winner.state)
        return winner

    def test_two_pending_forms_commit_only_one_first_decision(self):
        current = self.scenario.h17_v2
        winner = self.race(current, None, rollback=False)
        self.assertEqual(current.reviews.get(), winner)

    def test_two_forms_based_on_the_same_existing_review_conflict(self):
        earlier = self.scenario.h17_v1
        winner = self.race(earlier, self.scenario.review.pk, rollback=False)
        self.assertEqual(list(earlier.reviews.all()), [self.scenario.review, winner])

    def test_waiter_can_decide_after_rollback(self):
        earlier = self.scenario.h17_v1
        winner = self.race(earlier, self.scenario.review.pk, rollback=True)
        self.assertEqual(list(earlier.reviews.all()), [self.scenario.review, winner])
