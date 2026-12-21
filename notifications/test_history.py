"""Private delivery history and concurrent, CSRF-protected review of a lost response."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from secrets import token_urlsafe
from threading import Barrier
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

import psycopg
from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape
from procrastinate.contrib.django.models import ProcrastinateJob

from analysis import test_budget_races
from analysis.models import BudgetExhaustionEvent
from inbox.test_fixtures import create_inbox_scenario
from inbox.test_review_views import ReviewInputs

from .delivery import deliver_event
from .models import (
    DeliveryAttempt, DeliveryError, DeliveryResolution, DeliveryResult, DeliveryStatus,
    EventKind, NotificationEvent, NotificationItem, NotificationPreferences,
)
from .test_events import activate
from .test_fixtures import DeliveryTransport


START = datetime(2026, 12, 20, 17, tzinfo=UTC)
SECOND = timedelta(seconds=1)
CHAT = 761298341


def create_alert(scenario, preferences):
    item = NotificationItem.record(preferences=preferences, assessment=scenario.h17_v2, alert=False)
    return NotificationEvent.objects.create(
        pk=17, scope=preferences, recipient=item.recipient, kind=EventKind.ALERT, item=item, created_at=START,
    )


def submission(client, query=""):
    fields = ReviewInputs(reverse("notifications:resolve", args=[17]) + query)
    response = client.get(reverse("notifications:history") + query)
    fields.feed(response.content.decode())
    if set(fields.hidden) != {"csrfmiddlewaretoken", "attempt_id"}:
        raise AssertionError("The displayed review must carry its own CSRF token and attempt ID.")
    return {
        **fields.hidden, "reason": "Close without risking a duplicate.",
        "verification": "Checked the fictional private chat history.",
    }


class HistoryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.scenario = create_inbox_scenario()
        cls.owner = cls.scenario.review.reviewer
        cls.preferences = activate(NotificationPreferences(), CHAT)
        cls.event = create_alert(cls.scenario, cls.preferences)
        cls.attempt = DeliveryAttempt.objects.create(
            event=cls.event, number=1, started_at=START + SECOND, possible_send_at=START + 2 * SECOND,
        )
        cls.attempt.result = DeliveryResult.UNCERTAIN
        cls.attempt.error_code = DeliveryError.TIMEOUT
        cls.attempt.finished_at = START + 12 * SECOND
        cls.attempt.save()
        cls.event.status = DeliveryStatus.UNCERTAIN
        cls.event.save(update_fields=["status"])
        cls.history = reverse("notifications:history")
        cls.resolve = reverse("notifications:resolve", args=[cls.event.pk])

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        self.token = self.enterContext(patch("notifications.config._read_token"))
        self.send = self.enterContext(patch("httpx.Client.send"))
        self.queue = ProcrastinateJob.objects.count()

    def tearDown(self):
        self.token.assert_not_called()
        self.send.assert_not_called()
        self.assertEqual(ProcrastinateJob.objects.count(), self.queue)

    def budget(self, pk, instant):
        episode = BudgetExhaustionEvent.objects.create(
            period=self.scenario.period, created_at=instant, resolved_at=instant,
        )
        return NotificationEvent.objects.create(
            pk=pk, scope=self.preferences, recipient=self.event.recipient,
            kind=EventKind.BUDGET, exhaustion=episode, created_at=instant,
        )

    def test_login_returns_to_filtered_history_and_expired_session_cannot_close(self):
        password = token_urlsafe(32)
        self.owner.set_password(password)
        self.owner.save(update_fields=["password"])
        client = Client(enforce_csrf_checks=True)
        target = self.history + "?kind=alert&status=uncertain"
        with self.assertNumQueries(0):
            response = client.get(target)
        self.assertEqual(response.status_code, 302)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(urlsplit(response.url).path, reverse("login"))
        self.assertEqual(parse_qs(urlsplit(response.url).query), {"next": [target]})
        login = client.get(response.url)
        self.assertNotContains(login, "N-17")
        response = client.post(reverse("login"), {
            "username": self.owner.username, "password": password, "next": login.context["next"],
            "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
        }, follow=True)
        self.assertEqual(response.redirect_chain, [(target, 302)])
        self.assertContains(response, "N-17")
        data = submission(client)
        client.session.delete()
        self.assertRedirects(client.post(self.resolve, data), f"{reverse('login')}?next={self.resolve}",
                             fetch_redirect_response=False)
        self.assertFalse(DeliveryResolution.objects.exists())

    def test_ambiguous_owner_cannot_read_or_resolve(self):
        data = submission(self.client)
        get_user_model().objects.create_user(username="another-owner")
        self.assertEqual(self.client.get(self.history).status_code, 403)
        self.assertEqual(self.client.post(self.resolve, data).status_code, 403)
        self.assertFalse(DeliveryResolution.objects.exists())

    def test_navigation_a17_and_read_only_history_even_after_recipient_change(self):
        settings = reverse("notifications:settings")
        self.assertContains(self.client.get(settings), f'href="{self.history}"')
        activate(self.preferences, CHAT + 1)
        with self.settings(CREDENTIALS_MASTER_KEY_FILE=None):
            response = self.client.get(self.history)
        self.assertTemplateUsed(response, "notifications/history.html")
        self.assertIn("no-store", response.headers["Cache-Control"])
        assessment = self.scenario.h17_v2
        link = reverse("inbox:assessment_detail", args=[self.scenario.bruma.pk, assessment.resource_id, assessment.pk])
        for expected in (
            f'href="{settings}"', f'href="{link}"', "N-17 · Immediate alert", "Private chat ••••",
            "Delivery uncertain", "Timeout after possible submission", "Review pending",
            "Telegram may have received", "will not resend", "2026-12-20 17:00:01 UTC",
            "2026-12-20 17:00:02 UTC", "2026-12-20 17:00:12 UTC",
        ):
            self.assertContains(response, expected)
        self.assertContains(response, "Attempt 1", count=1)
        for private in (
            str(CHAT), str(CHAT + 1), bytes(self.event.recipient).hex(),
            bytes(self.preferences.recipient_ciphertext).decode(), assessment.provenance.url,
            assessment.result["description"], "Message ID", "Provider accepted", "sendMessage",
        ):
            self.assertFalse(private in response.content.decode(), "Unexpected private or provider data.")
        self.assertEqual(self.client.head(self.history).status_code, 200)
        self.assertEqual(self.client.get(self.resolve).status_code, 405)
        self.assertEqual(self.client.head(self.resolve).status_code, 405)
        self.assertEqual(self.client.get(self.history, {"action": "resend"}).status_code, 200)
        self.assertFalse(DeliveryResolution.objects.exists())
        self.assertEqual(self.event.attempts.get(), self.attempt)

    def test_filters_use_inclusive_utc_creation_dates_and_intersect_with_type_and_status(self):
        midnight = START.replace(hour=0)
        self.budget(101, midnight - timedelta(microseconds=1))
        self.budget(102, midnight)
        self.budget(103, midnight + timedelta(days=1, microseconds=-1))
        self.budget(104, midnight + timedelta(days=1))
        params = dict(date_from="2026-12-20", date_to="2026-12-20")
        with timezone.override("Europe/Paris"):
            response = self.client.get(self.history, params)
        self.assertEqual([e.pk for e in response.context["page"]], [103, 17, 102])
        self.assertContains(response, "2026-12-20 23:59:59 UTC")
        for extra, ids in (
            ({"kind": "alert"}, [17]), ({"status": "uncertain"}, [17]),
            ({"kind": "budget", "status": "pending"}, [103, 102]),
            ({"kind": "alert", "status": "pending"}, []),
        ):
            page = self.client.get(self.history, params | extra).context["page"]
            self.assertEqual([e.pk for e in page], ids)

    def test_multiple_reviews_bind_to_distinct_attempts_even_when_preferences_are_disabled(self):
        other = self.budget(110, START)
        attempt = DeliveryAttempt.objects.create(event=other, number=1, started_at=START, possible_send_at=START)
        attempt.finished_at = START + SECOND
        attempt.result = DeliveryResult.UNCERTAIN
        attempt.error_code = DeliveryError.INTERRUPTED
        attempt.save()
        other.status = DeliveryStatus.UNCERTAIN
        other.save(update_fields=["status"])
        self.preferences.enabled = False
        self.preferences.alert_policy = ""
        self.preferences.save()
        response = self.client.get(self.history)
        self.assertContains(response, "Close review without resending", count=2)
        self.assertNotContains(response, 'value="resend"')
        for event_id in (17, 110):
            self.assertContains(response, f'id="review-{event_id}-reason"', count=1)
        data = submission(self.client)
        crossed = self.client.post(reverse("notifications:resolve", args=[other.pk]), data)
        self.assertEqual(crossed.status_code, 409)
        self.assertFalse(DeliveryResolution.objects.exists())
        self.assertEqual(self.client.post(self.resolve, data).status_code, 302)
        self.assertEqual(DeliveryResolution.objects.get().attempt, self.attempt)
        self.assertContains(self.client.get(self.history), "Review pending", count=1)

    def test_pagination_is_stable_and_only_loads_attempts_for_the_displayed_page(self):
        params = {"kind": "budget", "status": "pending", "date_from": "2026-12-20"}
        self.budget(100, START)
        with CaptureQueriesContext(connection) as small:
            self.client.get(self.history, params)
        for pk in range(101, 126):
            self.budget(pk, START)
        with CaptureQueriesContext(connection) as large:
            first = self.client.get(self.history, params)
        self.assertEqual(len(small), len(large))
        self.assertEqual([e.pk for e in first.context["page"]], list(range(125, 100, -1)))
        self.assertContains(first, "Page 1 of 2")
        next_url = self.history + "?" + urlencode({**params, "page": 2})
        self.assertContains(first, f'rel="next" href="{escape(next_url)}"')
        second = self.client.get(next_url)
        self.assertEqual([e.pk for e in second.context["page"]], [100])
        self.assertContains(second, "Page 2 of 2")
        self.assertContains(second, "No delivery attempts yet.")
        previous = self.history + "?" + urlencode({**params, "page": 1})
        self.assertContains(second, f'rel="prev" href="{escape(previous)}"')
        self.assertNotContains(second, self.resolve)

    def test_invalid_filters_show_no_events_or_untrusted_values(self):
        marker = "FictionalPrivateMarker"
        for params in (
            {"kind": marker}, {"status": marker}, {"date_from": marker}, {"date_to": "9999-12-31"},
            {"date_from": "2026-12-21", "date_to": "2026-12-20"}, {"page": "0"}, {"page": "2"},
            {"page": marker}, {"status": ["pending", "uncertain"]}, {"unknown": marker},
        ):
            response = self.client.get(self.history, params)
            self.assertContains(response, "No results are shown.")
            self.assertNotContains(response, "N-17")
            self.assertNotContains(response, marker)

    def test_summary_retry_then_acceptance_displays_one_receipt_and_no_action(self):
        summary = NotificationEvent.record_summary(
            preferences=self.preferences, local_date=START.date(), cutoff_at=START, items=[self.event.item],
        )
        start = summary.created_at + SECOND
        first = DeliveryAttempt.objects.create(event=summary, number=1, started_at=start, possible_send_at=start)
        first.finished_at = start + SECOND
        first.result = DeliveryResult.REJECTED
        first.error_code = DeliveryError.RATE_LIMITED
        first.next_retry_at = first.finished_at + 30 * SECOND
        first.save()
        second = DeliveryAttempt.objects.create(
            event=summary, number=2, started_at=first.next_retry_at, possible_send_at=first.next_retry_at,
        )
        second.finished_at = second.started_at + SECOND
        second.result = DeliveryResult.ACCEPTED
        second.message_id = 856
        second.save()
        summary.status = DeliveryStatus.SENT
        summary.save(update_fields=["status"])
        response = self.client.get(self.history, {"kind": "summary", "status": "sent"})
        self.assertContains(response, "Daily summary")
        self.assertContains(response, "Rate limited")
        self.assertContains(response, first.next_retry_at.strftime("%Y-%m-%d %H:%M:%S UTC"))
        self.assertContains(response, "Message ID 856", count=1)
        self.assertLess(response.content.index(b"Attempt 1"), response.content.index(b"Attempt 2"))
        self.assertNotContains(response, "Close review")
        data = submission(self.client)
        data["attempt_id"] = second.pk
        self.assertEqual(self.client.post(reverse("notifications:resolve", args=[summary.pk]), data).status_code, 409)
        self.assertFalse(DeliveryResolution.objects.exists())

    def test_csrf_and_method_checks(self):
        data = submission(self.client)
        token = data.pop("csrfmiddlewaretoken")
        self.assertEqual(self.client.post(self.resolve, data).status_code, 403)
        self.assertEqual(self.client.post(self.resolve, data, HTTP_X_CSRFTOKEN="x" * 64).status_code, 403)
        self.assertEqual(self.client.post(self.history, data, HTTP_X_CSRFTOKEN=token).status_code, 405)
        for method in ("PUT", "DELETE", "PATCH"):
            self.assertEqual(self.client.generic(method, self.resolve, HTTP_X_CSRFTOKEN=token).status_code, 405)
        self.assertFalse(DeliveryResolution.objects.exists())

    def test_rejects_tampering_missing_evidence_and_unredacted_text_without_reflection(self):
        data = submission(self.client)
        marker = "FictionalPrivateMarker"
        for changes in (
            {"attempt_id": ""}, {"attempt_id": [self.attempt.pk, self.attempt.pk]},
            {"attempt_id": 2**63}, {"reason": " "}, {"verification": " "},
            {"reason": "password=" + marker}, {"verification": "message: " + marker},
            {"reason": marker * 100}, {"action": "resend"}, {"message_id": 456}, {"reviewer": marker},
        ):
            response = self.client.post(self.resolve, data | changes)
            self.assertContains(response, "Review not saved", status_code=400)
            self.assertNotContains(response, marker, status_code=400)
        self.assertEqual(self.client.post(self.resolve, data | {"attempt_id": self.attempt.pk + 1}).status_code, 409)
        self.assertEqual(self.client.post(reverse("notifications:resolve", args=[2**63]), data).status_code, 404)
        self.assertFalse(DeliveryResolution.objects.exists())

    def test_close_preserves_original_attempt_and_filter_and_rejects_a_second_decision(self):
        query = "?kind=alert&status=uncertain"
        data = submission(self.client, query)
        self.assertEqual(data["attempt_id"], str(self.attempt.pk))
        data["reason"] = "Checked <fictional> & closed."
        before = DeliveryAttempt.objects.values().get()
        response = self.client.post(self.resolve + query, data, follow=True)
        self.assertEqual(response.redirect_chain, [(self.history + query + "#event-17", 302)])
        review = DeliveryResolution.objects.get()
        self.assertEqual((review.attempt, review.reviewer), (self.attempt, self.owner))
        for expected in (
            "Review closed without resending", "Closing the review does not confirm delivery.",
            "Delivery uncertain", "Timeout after possible submission", self.owner.username,
            escape(data["reason"]), data["verification"], review.reviewed_at.strftime("%Y-%m-%d %H:%M:%S UTC"),
        ):
            self.assertContains(response, expected)
        for absent in ("Review pending", "Close review without resending", "Message ID", data["reason"]):
            self.assertNotContains(response, absent)
        conflict = self.client.post(self.resolve, data | {"reason": "Stale decision."})
        self.assertContains(conflict, "This review has changed", status_code=409)
        self.assertNotContains(conflict, "Stale decision.", status_code=409)
        self.assertEqual(DeliveryResolution.objects.count(), 1)
        self.assertEqual(DeliveryAttempt.objects.values().get(), before)
        self.event.refresh_from_db()
        self.assertEqual(self.event.status, DeliveryStatus.UNCERTAIN)


@override_settings(
    TELEGRAM_SENDER=True, TELEGRAM_REAL_ENABLED=True, TELEGRAM_TOKEN_FILE=None,
    TELEGRAM_ALLOWED_HOST="inbox.private.example", TELEGRAM_PRIVATE_ORIGIN="https://inbox.private.example",
)
class ConcurrentHistoryTests(TransactionTestCase):
    participate = test_budget_races.BudgetRaceTests.participate
    wait_for_blockers = test_budget_races.BudgetRaceTests.wait_for_blockers
    collect = test_budget_races.BudgetRaceTests.collect

    def test_two_sessions_close_a17_once_without_another_request_or_receipt(self):
        scenario = create_inbox_scenario()
        event = create_alert(scenario, activate(NotificationPreferences(), CHAT))
        transport = DeliveryTransport(lose_next_response=True)
        with patch("notifications.config._read_token", return_value="123:fictional_history"):
            self.assertEqual(deliver_event(event_id=event.pk, transport=transport), DeliveryStatus.UNCERTAIN)
        original = event.attempts.values().get()
        self.assertEqual(original["error_code"], DeliveryError.TIMEOUT)
        self.assertIsNone(original["message_id"])
        queue_size = ProcrastinateJob.objects.count()
        self.observer = psycopg.connect(**connection.get_connection_params(), autocommit=True)
        self.addCleanup(self.observer.close)
        self.observer_pid = self.observer.info.backend_pid
        clients = [Client(enforce_csrf_checks=True) for _ in range(2)]
        for client in clients:
            client.force_login(scenario.review.reviewer)
        forms = [submission(client) | {"reason": f"Owner decision {i}."} for i, client in enumerate(clients)]
        self.assertEqual(forms[0]["attempt_id"], forms[1]["attempt_id"])
        path = reverse("notifications:resolve", args=[event.pk])

        def submit(index):
            return clients[index].post(path, forms[index]).status_code

        barrier, pids = Barrier(3, timeout=10), [None, None]
        with patch("httpx.Client.send") as send, ThreadPoolExecutor(2) as pool:
            with transaction.atomic():
                NotificationEvent.objects.select_for_update().get(pk=event.pk)
                blocker = connection.connection.info.backend_pid
                futures = [pool.submit(self.participate, i, barrier, pids, submit) for i in range(2)]
                barrier.wait()
                self.wait_for_blockers(pids, blocker)
                self.assertFalse(DeliveryResolution.objects.exists())
            outcomes = self.collect(futures, pids)
            self.assertCountEqual(outcomes, [(302, None), (409, None)])
            winner = outcomes.index((302, None))
            review = DeliveryResolution.objects.get()
            self.assertEqual(review.reason, forms[winner]["reason"])
            self.assertEqual(review.attempt_id, original["id"])
            self.assertEqual(event.attempts.values().get(), original)
            for client in clients:
                response = client.get(reverse("notifications:history"))
                self.assertContains(response, "Delivery uncertain")
                self.assertContains(response, review.reason)
                self.assertNotContains(response, "Message ID")
                self.assertNotContains(response, "Review pending")
            send.assert_not_called()
        self.assertIsNone(deliver_event(event_id=event.pk, transport=transport))
        self.assertEqual(transport.attempts, 1)
        self.assertEqual(ProcrastinateJob.objects.count(), queue_size)
