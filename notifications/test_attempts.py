from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, timedelta, timezone
from threading import Barrier

from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, connections, transaction
from django.db.models import ProtectedError
from django.test import TestCase, TransactionTestCase

from inbox.test_fixtures import create_inbox_scenario

from .models import (
    DeliveryAttempt, DeliveryError, DeliveryResolution, DeliveryResult, DeliveryStatus,
    NotificationItem, NotificationPreferences,
)
from .test_events import activate


SECOND = timedelta(seconds=1)


def create_alert(preferences, assessment):
    return NotificationItem.record(preferences=preferences, assessment=assessment, alert=True).alert


class DeliveryAttemptTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        scenario = create_inbox_scenario()
        cls.owner = scenario.review.reviewer
        preferences = activate(NotificationPreferences())
        cls.event = create_alert(preferences, scenario.h17_v2)
        cls.other = create_alert(preferences, scenario.orla_h17)
        cls.start = max(cls.event.created_at, cls.other.created_at) + SECOND
        cls.mark = cls.start + SECOND
        cls.end = cls.mark + SECOND
        cls.retry = cls.end + 30 * SECOND

    def begin(self, number=1, **changes):
        fields = dict(event=self.event, number=number, started_at=self.start)
        return DeliveryAttempt.objects.create(**(fields | changes))

    def timeout(self):
        attempt = self.begin(possible_send_at=self.mark)
        attempt.result = DeliveryResult.UNCERTAIN
        attempt.error_code = DeliveryError.TIMEOUT
        attempt.finished_at = self.end
        attempt.save()
        return attempt

    def review(self, attempt, **changes):
        fields = dict(
            attempt=attempt, reviewer=self.owner, reviewed_at=self.end + SECOND,
            reason="Delivery could not be established.", verification="Checked the private chat history.",
        )
        return DeliveryResolution.objects.create(**(fields | changes))

    def assert_database_rejects(self, constraint, **changes):
        fields = dict(event=self.event, number=1, started_at=self.start)
        with self.assertRaises(IntegrityError) as error, transaction.atomic():
            # Use Django's base manager to exercise PostgreSQL below the history guards.
            DeliveryAttempt._base_manager.bulk_create([DeliveryAttempt(**(fields | changes))])
        self.assertEqual(error.exception.__cause__.diag.constraint_name, constraint)

    def test_number_per_event_and_one_active_even_with_different_numbers(self):
        first = self.begin()
        self.begin(event=self.other)
        self.assert_database_rejects("unique_active_or_final_delivery", number=2)
        first.result = DeliveryResult.NOT_SENT
        first.error_code = DeliveryError.INTERRUPTED
        first.finished_at = self.end
        first.next_retry_at = self.retry
        first.save()
        self.assert_database_rejects("unique_delivery_attempt_number")
        for number in (0, 4):
            self.assert_database_rejects("delivery_attempt_limit", number=number)
        self.assertEqual(DeliveryAttempt.objects.count(), 2)

    def test_sequential_retries_preserve_errors_schedule_and_receipt(self):
        with self.assertRaises(ValidationError):
            self.begin(2)
        first = self.begin()
        first.result = DeliveryResult.NOT_SENT
        first.error_code = DeliveryError.INTERRUPTED
        first.finished_at = self.end
        first.next_retry_at = self.retry
        first.save()
        with self.assertRaises(ValidationError):
            self.begin(2, started_at=self.retry - SECOND)
        second = self.begin(2, started_at=self.retry, possible_send_at=self.retry)
        second.result = DeliveryResult.REJECTED
        second.error_code = DeliveryError.RATE_LIMITED
        second.finished_at = self.retry + SECOND
        second.next_retry_at = second.finished_at + 60 * SECOND
        second.save()
        third = self.begin(3, started_at=second.next_retry_at)
        third.possible_send_at = third.started_at + SECOND
        third.save(update_fields=["possible_send_at"])
        third.result = DeliveryResult.ACCEPTED
        third.finished_at = third.possible_send_at + SECOND
        third.message_id = 17
        third.save()
        self.assertEqual(list(self.event.attempts.values_list(
            "number", "result", "error_code", "next_retry_at", "message_id",
        )), [
            (1, "not_sent", "interrupted", self.retry, None),
            (2, "rejected", "rate_limited", second.next_retry_at, None),
            (3, "accepted", "", None, 17),
        ])
        with self.assertRaises(ValidationError):
            self.review(third, reviewed_at=third.finished_at)
        third.message_id = 18
        with self.assertRaises(ValidationError):
            third.save()
        self.assertEqual(self.event.attempts.last().message_id, 17)

    def test_database_enforces_times_even_when_marker_is_optional(self):
        for changes in (
            dict(possible_send_at=self.start - SECOND),
            dict(result="not_sent", error_code="interrupted", finished_at=self.start - SECOND),
            dict(possible_send_at=self.mark, result="uncertain", error_code="timeout", finished_at=self.start),
        ):
            self.assert_database_rejects("delivery_attempt_chronology", **changes)
        for changes in (
            dict(finished_at=self.end), dict(error_code="timeout"),
            dict(result="uncertain", error_code="timeout", finished_at=self.end),
            dict(result="accepted", message_id=17, possible_send_at=self.mark),
            dict(result="not_sent", error_code="interrupted", possible_send_at=self.mark, finished_at=self.end),
            dict(result="uncertain", error_code="unknown", possible_send_at=self.mark, finished_at=self.end),
        ):
            self.assert_database_rejects("delivery_attempt_result", **changes)

    def test_only_acceptance_can_have_a_positive_receipt(self):
        finished = dict(possible_send_at=self.mark, finished_at=self.end)
        for changes in (
            dict(result="accepted"), dict(result="accepted", message_id=0),
            dict(result="uncertain", error_code="timeout", message_id=17),
            dict(result="rejected", error_code="rejected", message_id=17),
        ):
            self.assert_database_rejects("delivery_receipt_only_on_acceptance", **finished, **changes)
        self.assert_database_rejects("delivery_receipt_only_on_acceptance", message_id=17)

    def test_no_retry_for_uncertainty_permanent_rejection_acceptance_or_exhaustion(self):
        for changes in (
            dict(result="uncertain", error_code="timeout"),
            dict(result="rejected", error_code="rejected"),
            dict(result="accepted", message_id=17),
            dict(result="rejected", error_code="rate_limited", number=3),
            dict(result="rejected", error_code="rate_limited", next_retry_at=self.end),
        ):
            fields = dict(possible_send_at=self.mark, finished_at=self.end, next_retry_at=self.retry)
            self.assert_database_rejects("delivery_retry_after_safe_failure", **(fields | changes))
        self.assert_database_rejects("delivery_retry_after_safe_failure", next_retry_at=self.retry)

    def test_aware_instants_are_normalized_and_naive_values_rejected(self):
        local = timezone(timedelta(hours=2))
        with self.assertRaisesMessage(ValidationError, "predate"):
            self.begin(started_at=self.event.created_at - SECOND)
        for field in ("started_at", "possible_send_at", "finished_at", "next_retry_at"):
            with self.subTest(field=field), self.assertRaisesMessage(ValidationError, "aware delivery"):
                self.begin(**{field: self.mark.replace(tzinfo=None)})
        attempt = self.begin(started_at=self.start.astimezone(local), possible_send_at=self.mark.astimezone(local))
        self.assertIs(attempt.started_at.tzinfo, UTC)
        self.assertIs(attempt.possible_send_at.tzinfo, UTC)
        attempt.refresh_from_db()
        self.assertEqual((attempt.started_at, attempt.possible_send_at), (self.start, self.mark))

    def test_marker_must_precede_result_and_cannot_be_erased_or_moved(self):
        attempt = self.begin()
        stale = DeliveryAttempt.objects.get()
        attempt.possible_send_at = self.mark
        attempt.finished_at = self.end
        attempt.result = DeliveryResult.UNCERTAIN
        attempt.error_code = DeliveryError.TIMEOUT
        with self.assertRaises(ValidationError):
            attempt.save()
        attempt.refresh_from_db()
        attempt.possible_send_at = self.mark
        attempt.save()
        with self.assertRaises(ValidationError):
            stale.save()
        for changes in (dict(possible_send_at=self.end), dict(event=self.other), dict(started_at=self.mark)):
            attempt.refresh_from_db()
            for key, value in changes.items():
                setattr(attempt, key, value)
            with self.assertRaises(ValidationError):
                attempt.save()
        self.assertEqual(self.event.attempts.get().possible_send_at, self.mark)

    def test_human_closure_preserves_timeout_and_never_grants_a_retry(self):
        attempt = self.timeout()
        self.event.status = DeliveryStatus.UNCERTAIN
        self.event.save(update_fields=["status"])
        decision = self.review(attempt)
        with self.assertRaises(ValidationError):
            self.review(attempt)
        decision.reason = "Revised."
        with self.assertRaises(ValidationError):
            decision.save()
        decision.refresh_from_db()
        self.assertEqual(decision.reason, "Delivery could not be established.")
        self.assertEqual(decision.verification, "Checked the private chat history.")
        self.assertEqual((decision.reviewer, decision.reviewed_at), (self.owner, self.end + SECOND))
        self.event.refresh_from_db()
        self.assertEqual(self.event.status, DeliveryStatus.UNCERTAIN)
        self.assert_database_rejects("unique_active_or_final_delivery", number=2, started_at=self.retry)
        stored = self.event.attempts.get()
        self.assertEqual((stored.result, stored.error_code, stored.message_id), ("uncertain", "timeout", None))
        self.assertEqual(stored.resolution, decision)
        for parent in (self.event, self.owner):
            with self.assertRaises(ProtectedError):
                parent.delete()
        for row in (stored, decision):
            with self.assertRaises(ValidationError):
                row.delete()
            with self.assertRaises(ValidationError):
                type(row).objects.all().delete()
        with self.assertRaises(ValidationError):
            DeliveryAttempt.objects.update(result="accepted", message_id=17)
        with self.assertRaises(ValidationError):
            DeliveryResolution.objects.bulk_create(
                [decision], update_conflicts=True, unique_fields=["attempt"], update_fields=["reason"],
            )

    def test_late_acceptance_cannot_replace_an_uncertain_result(self):
        attempt = self.begin(possible_send_at=self.mark)
        late = DeliveryAttempt.objects.get()
        attempt.result = DeliveryResult.UNCERTAIN
        attempt.error_code = DeliveryError.TIMEOUT
        attempt.finished_at = self.end
        attempt.save()
        late.result = DeliveryResult.ACCEPTED
        late.message_id = 17
        late.finished_at = self.end + SECOND
        with self.assertRaises(ValidationError):
            late.save()
        late.refresh_from_db()
        self.assertEqual((late.result, late.message_id), (DeliveryResult.UNCERTAIN, None))

    def test_review_requires_uncertainty_active_owner_reason_verification_and_time(self):
        with self.assertRaises(ValidationError):
            self.review(self.begin(event=self.other))
        attempt = self.timeout()
        for changes in (
            dict(reason="  "), dict(verification=""), dict(reviewed_at=self.mark),
            dict(reviewed_at=self.end.replace(tzinfo=None)),
        ):
            with self.assertRaises(ValidationError):
                self.review(attempt, **changes)
        type(self.owner).objects.filter(pk=self.owner.pk).update(is_active=False)
        with self.assertRaises(ValidationError):
            self.review(attempt)
        self.assertFalse(DeliveryResolution.objects.exists())

    def test_rejected_input_errors_and_representations_do_not_disclose_payloads(self):
        token = "123456:fictional-token-not-for-delivery"
        body = "Fictional full message"
        raw = f"https://example.invalid/bot{token} body={body}"
        attempt = self.timeout()
        with self.assertNoLogs("django"):
            for row, fields in (
                (attempt, ("result", "error_code", "message_id", "finished_at")),
                (DeliveryResolution(attempt=attempt, reviewer=self.owner, reason="Checked.", verification="Reviewed."),
                 ("reason", "verification")),
            ):
                for field in fields:
                    old = getattr(row, field)
                    setattr(row, field, raw)
                    with self.assertRaises(ValidationError) as error:
                        row.save()
                    for rendered in (str(row), repr(row), str(error.exception), repr(error.exception)):
                        self.assertNotIn(token, rendered)
                        self.assertNotIn(body, rendered)
                    setattr(row, field, old)
                self.assertFalse({"body", "message", "token", "payload", "response"}.intersection(
                    field.name for field in row._meta.fields
                ))
        self.assertFalse(DeliveryResolution.objects.exists())

    def test_outer_rollback_preserves_the_original_active_record(self):
        attempt = self.begin(possible_send_at=self.mark)
        with transaction.atomic():
            attempt.result = DeliveryResult.UNCERTAIN
            attempt.error_code = DeliveryError.TIMEOUT
            attempt.finished_at = self.end
            attempt.save()
            self.review(attempt)
            transaction.set_rollback(True)
        attempt.refresh_from_db()
        self.assertEqual(attempt.result, DeliveryResult.ACTIVE)
        self.assertEqual(attempt.possible_send_at, self.mark)
        self.assertIsNone(attempt.finished_at)
        self.assertFalse(DeliveryResolution.objects.exists())


class ConcurrentAttemptTests(TransactionTestCase):
    def test_independent_sessions_cannot_insert_two_active_numbers(self):
        scenario = create_inbox_scenario()
        event = create_alert(activate(NotificationPreferences()), scenario.h17_v2)
        barrier = Barrier(2)

        def insert(number):
            try:
                with transaction.atomic(), connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '5s'")
                    cursor.execute("SELECT pg_backend_pid()")
                    pid = cursor.fetchone()[0]
                    barrier.wait(timeout=5)
                    # Bypass model validation to challenge the partial index itself.
                    DeliveryAttempt._base_manager.bulk_create([DeliveryAttempt(event_id=event.pk, number=number)])
                return pid, "committed"
            except IntegrityError as error:
                return pid, error.__cause__.diag.constraint_name
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(insert, (1, 2)))
        self.assertEqual(len({pid for pid, _ in results}), 2)
        self.assertCountEqual([status for _, status in results], ["committed", "unique_active_or_final_delivery"])
        self.assertEqual(event.attempts.get().result, DeliveryResult.ACTIVE)
