from dataclasses import replace
from itertools import product
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from analysis.schema import CONFIDENCES, PRIORITIES
from inbox.test_fixtures import create_inbox_scenario

from .models import EventKind
from .policy import NotificationDecision, NotificationPolicy, NotificationTrigger, classify_notification


ACTIVE = NotificationPolicy(
    enabled=True, complete=True, alert_policy="high_or_critical", initial_batch_policy="summary_only",
    permission_policy="inbox_only", error_policy="inbox_only", budget_policy="once_per_episode",
)


class NotificationPolicyTests(SimpleTestCase):
    def assessment(self, **changes):
        inputs = {
            "policy": ACTIVE, "trigger": NotificationTrigger.INCREMENTAL, "created": True,
            "automatic": True, "priority": "high", "confidence": "low",
        }
        return classify_notification(**(inputs | changes))

    def test_all_twelve_incremental_combinations_keep_confidence_separate(self):
        alerts = 0
        for priority, confidence in product(PRIORITIES, CONFIDENCES):
            with self.subTest(priority=priority, confidence=confidence):
                decision = self.assessment(priority=priority, confidence=confidence)
                self.assertTrue(decision.include_in_summary)
                if priority in ("high", "critical"):
                    self.assertEqual(decision.immediate, EventKind.ALERT)
                    self.assertEqual(decision.reason, "high_or_critical")
                    alerts += 1
                else:
                    self.assertIsNone(decision.immediate)
                    self.assertEqual(decision.reason, "low_or_medium")
        self.assertEqual(len(PRIORITIES) * len(CONFIDENCES), 12)
        self.assertEqual(alerts, 6)

    def test_initial_batch_results_are_summary_only_at_every_priority(self):
        for priority, confidence in product(PRIORITIES, CONFIDENCES):
            with self.subTest(priority=priority, confidence=confidence):
                decision = self.assessment(
                    trigger=NotificationTrigger.ACCEPTED_INITIAL_BATCH, priority=priority, confidence=confidence,
                )
                self.assertEqual(decision, NotificationDecision(reason="initial_batch", include_in_summary=True))

    def test_unchanged_resource_and_replays_are_silent(self):
        self.assertEqual(
            self.assessment(trigger=NotificationTrigger.UNCHANGED, created=False),
            NotificationDecision(reason="unchanged_resource"),
        )
        for trigger in (NotificationTrigger.INCREMENTAL, NotificationTrigger.ACCEPTED_INITIAL_BATCH):
            self.assertEqual(self.assessment(trigger=trigger, created=False), NotificationDecision(reason="repeat"))

    def test_manual_comparison_never_creates_a_summary_item_or_alert(self):
        for trigger in (NotificationTrigger.INCREMENTAL, NotificationTrigger.ACCEPTED_INITIAL_BATCH):
            self.assertEqual(
                self.assessment(trigger=trigger, automatic=False, priority="critical"),
                NotificationDecision(reason="manual_comparison"),
            )

    def test_no_operational_defaults_for_missing_disabled_or_incomplete_preferences(self):
        for policy, reason in (
            (None, "incomplete_preferences"),
            (replace(ACTIVE, complete=False), "incomplete_preferences"),
            (replace(ACTIVE, enabled=False), "disabled_preferences"),
        ):
            for trigger in NotificationTrigger:
                with self.subTest(reason=reason, trigger=trigger):
                    self.assertEqual(self.assessment(policy=policy, trigger=trigger), NotificationDecision(reason=reason))

    def test_each_policy_must_be_explicitly_approved_even_if_marked_complete(self):
        for field in ("alert_policy", "initial_batch_policy", "permission_policy", "error_policy", "budget_policy"):
            for value in ("", "proposed"):
                policy = replace(ACTIVE, **{field: value})
                for trigger in NotificationTrigger:
                    with self.subTest(field=field, value=value, trigger=trigger):
                        self.assertEqual(
                            self.assessment(policy=policy, trigger=trigger),
                            NotificationDecision(reason="unapproved_policy"),
                        )

    def test_automatic_alone_cannot_establish_origin_or_valid_assessment(self):
        for trigger in (None, "pending", "rejected", "invalidated", "unknown"):
            self.assertEqual(self.assessment(trigger=trigger), NotificationDecision(reason="unknown_origin"))
        for changes in (
            {"automatic": None}, {"automatic": "false"}, {"priority": None}, {"priority": "urgent"},
            {"confidence": None}, {"confidence": "critical"},
        ):
            with self.subTest(changes=changes):
                self.assertEqual(self.assessment(**changes), NotificationDecision(reason="invalid_assessment"))

    def test_permission_requests_and_operational_failures_stay_private(self):
        for trigger, reason in (
            (NotificationTrigger.PERMISSION_REQUEST, "permission_inbox_only"),
            (NotificationTrigger.OPERATIONAL_ERROR, "error_inbox_only"),
        ):
            for created in (True, False):
                self.assertEqual(
                    classify_notification(policy=ACTIVE, trigger=trigger, created=created),
                    NotificationDecision(reason=reason),
                )

    def test_budget_episode_has_a_separate_notice_and_never_opens_a_summary(self):
        trigger = NotificationTrigger.BUDGET_EXHAUSTED
        self.assertEqual(
            classify_notification(policy=ACTIVE, trigger=trigger, created=True),
            NotificationDecision(reason="new_exhaustion_episode", immediate=EventKind.BUDGET),
        )
        self.assertEqual(
            classify_notification(policy=ACTIVE, trigger=trigger, created=False),
            NotificationDecision(reason="repeat"),
        )


class NotificationScenarioTests(TestCase):
    def test_h17_h18_and_unchanged_resource_classify_without_side_effects(self):
        scenario = create_inbox_scenario()
        cases = (
            (scenario.h17_v2, NotificationTrigger.INCREMENTAL, True, "high", "low",
             NotificationDecision(reason="high_or_critical", immediate=EventKind.ALERT, include_in_summary=True)),
            (scenario.h18, NotificationTrigger.INCREMENTAL, True, "medium", "high",
             NotificationDecision(reason="low_or_medium", include_in_summary=True)),
            (scenario.unchanged, NotificationTrigger.UNCHANGED, False, "low", "low",
             NotificationDecision(reason="unchanged_resource")),
        )
        with (
            self.assertNumQueries(0), self.assertNoLogs("notifications"),
            patch("socket.socket.connect", side_effect=AssertionError("Unexpected connection")),
            patch("notifications.config._read_token", side_effect=AssertionError("Unexpected token read")),
        ):
            for assessment, trigger, created, priority, confidence, expected in cases:
                self.assertEqual((assessment.result["priority"], assessment.result["confidence"]), (priority, confidence))
                for _ in range(2):
                    decision = classify_notification(
                        policy=ACTIVE, trigger=trigger, created=created, automatic=assessment.automatic,
                        priority=assessment.result["priority"], confidence=assessment.result["confidence"],
                    )
                    self.assertEqual(decision, expected)
