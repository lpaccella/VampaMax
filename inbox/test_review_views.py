from datetime import timedelta
from html.parser import HTMLParser
from secrets import token_urlsafe
from urllib.parse import parse_qs, urlsplit

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape

from analysis.models import AssessmentReview, ReviewState
from inventory.models import Observation

from .test_fixtures import ScenarioClock, create_inbox_scenario


class ReviewInputs(HTMLParser):
    """Read the actual review form, ignoring the header's sign-out token."""

    def __init__(self, url):
        super().__init__()
        self.url = url
        self.inside = False
        self.hidden = {}
        self.options = []

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "form":
            self.inside = fields.get("action") == self.url and fields.get("method") == "post"
        elif self.inside and tag == "input" and fields.get("type") == "hidden":
            self.hidden[fields["name"]] = fields.get("value", "")
        elif self.inside and tag == "option" and fields.get("value"):
            self.options.append(fields["value"])

    def handle_endtag(self, tag):
        if tag == "form":
            self.inside = False


class ReviewViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        clock = ScenarioClock(timezone.now() - timedelta(days=1))
        cls.scenario = create_inbox_scenario(clock=clock)
        cls.owner = cls.scenario.review.reviewer
        cls.previous = cls.scenario.h17_v1
        cls.current = cls.scenario.h17_v2
        cls.old_url = reverse("inbox:assessment_detail", args=[
            cls.scenario.bruma.pk, cls.previous.resource_id, cls.previous.pk,
        ])
        cls.url = reverse("inbox:assessment_detail", args=[
            cls.scenario.bruma.pk, cls.current.resource_id, cls.current.pk,
        ])

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.owner)

    def inputs(self, url):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        fields = ReviewInputs(url)
        fields.feed(response.content.decode())
        self.assertCountEqual(fields.hidden.keys(), ["csrfmiddlewaretoken", "assessment_id", "expected_review_id"])
        self.assertTrue(fields.hidden["csrfmiddlewaretoken"])
        return fields

    def decision(self, url, **changes):
        return {
            **self.inputs(url).hidden, "state": "confirmed",
            "reason": "The fictional publisher verified unintended publication.", **changes,
        }

    def test_sign_in_returns_to_the_exact_historical_assessment(self):
        password = token_urlsafe(32)
        self.owner.set_password(password)
        self.owner.save(update_fields=["password"])
        client = Client(enforce_csrf_checks=True)
        with self.assertNumQueries(0):
            response = client.get(self.old_url)
        self.assertEqual(response.status_code, 302)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(urlsplit(response.url).path, reverse("login"))
        self.assertEqual(parse_qs(urlsplit(response.url).query), {"next": [self.old_url]})
        login = client.get(response.url)
        self.assertNotContains(login, self.scenario.review.reason)
        self.assertNotContains(login, self.previous.evidence_version)
        detail = client.post(reverse("login"), {
            "username": self.owner.username, "password": password, "next": login.context["next"],
            "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
        }, follow=True)
        self.assertEqual(detail.redirect_chain, [(self.old_url, 302)])
        self.assertContains(detail, self.previous.evidence_version)
        self.assertContains(detail, self.scenario.review.reason)

    def test_expired_session_cannot_post_with_a_previously_valid_form(self):
        data = self.decision(self.url)
        self.client.session.delete()
        response = self.client.post(self.url, data)
        self.assertRedirects(response, f"{reverse('login')}?next={self.url}", fetch_redirect_response=False)
        self.assertFalse(self.current.reviews.exists())

    def test_get_and_head_are_read_only_and_other_write_methods_are_disallowed(self):
        response = self.client.get(self.url, {"state": "confirmed", "reason": "Ignored query text"})
        self.assertTemplateUsed(response, "inbox/detail.html")
        self.assertTemplateUsed(response, "inbox/history.html")
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertContains(response, "Pending review")
        self.assertContains(response, "No decisions recorded for this assessment.")
        self.assertNotContains(response, self.scenario.review.reason)
        self.assertNotContains(response, "Ignored query text")
        self.assertEqual(self.client.head(self.url).status_code, 200)
        token = self.inputs(self.url).hidden["csrfmiddlewaretoken"]
        for method in ("PUT", "PATCH", "DELETE"):
            with self.subTest(method=method):
                result = self.client.generic(method, self.url, HTTP_X_CSRFTOKEN=token)
                self.assertEqual(result.status_code, 405)
        self.assertFalse(self.current.reviews.exists())

    def test_csrf_cookie_alone_and_incorrect_token_are_rejected(self):
        data = self.decision(self.url)
        del data["csrfmiddlewaretoken"]
        self.assertEqual(self.client.post(self.url, data).status_code, 403)
        data["csrfmiddlewaretoken"] = "invalid"
        self.assertEqual(self.client.post(self.url, data).status_code, 403)
        self.assertFalse(self.current.reviews.exists())

    def test_choices_and_expected_identity_match_the_displayed_history(self):
        pending = self.inputs(self.url)
        self.assertEqual(pending.hidden["assessment_id"], str(self.current.pk))
        self.assertEqual(pending.hidden["expected_review_id"], "")
        self.assertCountEqual(pending.options, ["in_review", "confirmed", "false_positive", "dismissed"])
        earlier = self.inputs(self.old_url)
        self.assertEqual(earlier.hidden["expected_review_id"], str(self.scenario.review.pk))
        self.assertCountEqual(earlier.options, ["confirmed", "false_positive", "dismissed"])

    def test_success_uses_session_author_and_escapes_history_with_utc_time(self):
        self.owner.username = "Owner <fictional>"
        self.owner.save(update_fields=["username"])
        reason = 'Reviewed <script>alert("fictional")</script> & verified attribution.'
        data = self.decision(self.url, reason=reason, reviewer="forged", reviewer_id=self.owner.pk + 1,
                             author="forged", reviewed_at="2001-01-01", next=self.old_url)
        before = timezone.now()
        response = self.client.post(self.url, data, follow=True)
        self.assertEqual(response.redirect_chain, [(self.url, 302)])
        review = self.current.reviews.get()
        self.assertEqual(review.reviewer_id, self.owner.pk)
        self.assertEqual(review.state, ReviewState.CONFIRMED)
        self.assertEqual(review.reason, reason)
        self.assertGreaterEqual(review.reviewed_at, before)
        self.assertContains(response, review.reviewed_at.strftime("%Y-%m-%d %H:%M:%S UTC"))
        self.assertContains(response, escape(self.owner.username))
        self.assertContains(response, escape(reason))
        self.assertNotContains(response, reason)
        self.assertNotContains(response, "forged")
        self.assertContains(response, "describe the evidence of remediation")
        self.assertCountEqual(self.inputs(self.url).options, ["in_review", "resolved"])

    def test_historical_post_preserves_first_decision_and_leaves_v2_pending(self):
        original = self.scenario.review
        reason = "The fictional registry confirms intentional publication of the earlier contract."
        data = self.decision(self.old_url, state="false_positive", reason=reason)
        response = self.client.post(self.old_url, data, follow=True)
        self.assertEqual(response.redirect_chain, [(self.old_url, 302)])
        self.assertContains(response, "Historical assessment")
        self.assertContains(response, f'href="{self.url}"')
        self.assertContains(response, "False positive")
        self.assertContains(response, original.reason)
        self.assertContains(response, reason)
        self.assertLess(response.content.index(reason.encode()), response.content.index(original.reason.encode()))
        self.assertEqual(list(self.previous.reviews.values_list("state", "reason")), [
            (ReviewState.IN_REVIEW, original.reason), (ReviewState.FALSE_POSITIVE, reason),
        ])
        self.assertEqual(self.inputs(self.old_url).options, ["in_review"])
        current = self.client.get(self.url)
        self.assertContains(current, "Pending review")
        self.assertNotContains(current, reason)
        self.assertFalse(self.current.reviews.exists())

    def test_duplicate_submission_conflicts_even_if_transition_is_no_longer_offered(self):
        data = self.decision(self.url)
        self.assertRedirects(self.client.post(self.url, data), self.url)
        response = self.client.post(self.url, data)
        self.assertContains(response, "This review has changed", status_code=409)
        self.assertContains(response, "Reload this assessment", status_code=409)
        self.assertContains(response, data["reason"], count=1, status_code=409)
        self.assertNotContains(response, "Save decision", status_code=409)
        self.assertEqual(self.current.reviews.count(), 1)

    def test_stale_review_shows_the_winner_without_replaying_the_losing_reason(self):
        first = self.decision(self.old_url)
        stale = self.decision(self.old_url, state="dismissed", reason="Discard this stale submission.")
        self.assertRedirects(self.client.post(self.old_url, first), self.old_url)
        response = self.client.post(self.old_url, stale)
        self.assertContains(response, first["reason"], status_code=409)
        self.assertNotContains(response, stale["reason"], status_code=409)
        self.assertEqual(self.previous.reviews.count(), 2)
        self.assertEqual(self.previous.review_state, ReviewState.CONFIRMED)

    def test_invalid_reason_or_state_returns_an_error_without_reflecting_input(self):
        marker = "FictionalPrivateMarker"
        for changes, message in (
            ({"reason": " \n\t  "}, "Give a reason"),
            ({"reason": f"password={marker}"}, "Remove sensitive"),
            ({"reason": marker * 100}, "at most 1500"),
            ({"state": marker}, "Choose a valid decision"),
            ({"state": "resolved"}, "Choose a permitted review transition"),
        ):
            with self.subTest(message=message):
                response = self.client.post(self.url, self.decision(self.url, **changes))
                self.assertContains(response, message, status_code=400)
                self.assertNotContains(response, marker, status_code=400)
                self.assertContains(response, "Save decision", status_code=400)
        self.assertFalse(self.current.reviews.exists())

    def test_missing_repeated_or_mismatched_form_identity_cannot_target_another_assessment(self):
        data = self.decision(self.url)
        missing = data.copy()
        del missing["expected_review_id"]
        for invalid in (
            missing, {**data, "expected_review_id": ["1", ""]},
            {**data, "assessment_id": self.previous.pk}, {**data, "expected_review_id": "invalid"},
        ):
            self.assertEqual(self.client.post(self.url, invalid).status_code, 400)
        self.assertFalse(self.current.reviews.exists())

    def test_crossed_company_resource_or_assessment_returns_404_for_get_and_post(self):
        other = self.scenario.orla_h17
        data = self.decision(self.old_url)
        for identities in (
            (self.scenario.orla.pk, self.previous.resource_id, self.previous.pk),
            (self.scenario.bruma.pk, self.scenario.h18.resource_id, self.previous.pk),
            (self.scenario.bruma.pk, self.previous.resource_id, other.pk),
        ):
            url = reverse("inbox:assessment_detail", args=identities)
            for result in (self.client.get(url), self.client.post(url, data)):
                self.assertNotContains(result, self.scenario.review.reason, status_code=404)
        self.assertEqual(AssessmentReview.objects.get(), self.scenario.review)

    def test_foreign_observation_cannot_expose_review_history(self):
        Observation.objects.filter(pk=self.previous.observation_id).update(
            search_run_query=self.scenario.orla_h17.observation.search_run_query,
        )
        self.assertNotContains(self.client.get(self.old_url), self.scenario.review.reason, status_code=404)
