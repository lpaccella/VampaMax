import re
from dataclasses import replace
from datetime import timedelta
from secrets import token_urlsafe
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.sessions.models import Session
from django.core.exceptions import ImproperlyConfigured
from django.test import Client, TestCase, override_settings
from django.urls import resolve, reverse
from django.utils import timezone

from analysis.models import Assessment, BudgetExhaustionEvent
from inbox.test_fixtures import (
    create_assessment, create_company_query, create_inbox_scenario, make_reference, record_page,
)
from inventory.models import Observation, Provenance, Resource

from .links import assessment_link, directory_link, inbox_link
from .messages import MAX_MESSAGE_LENGTH, NotificationMessage
from .models import DeliveryStatus, EventKind, NotificationEvent, NotificationItem, NotificationPreferences


HOST = "inbox.private.example"
ORIGIN = f"https://{HOST}"


@override_settings(
    TELEGRAM_ALLOWED_HOST=HOST, TELEGRAM_PRIVATE_ORIGIN=ORIGIN + ":443/",
    TELEGRAM_REAL_ENABLED=False, TELEGRAM_SENDER=False, TELEGRAM_TOKEN_FILE=None,
    ALLOWED_HOSTS=[HOST],
)
class NotificationMessageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.scenario = create_inbox_scenario()
        cls.owner = cls.scenario.review.reviewer
        cls.password = token_urlsafe(32)
        cls.owner.set_password(cls.password)
        cls.owner.save(update_fields=["password"])
        cls.preferences = NotificationPreferences()
        cls.preferences.set_recipient(761298341)
        cls.preferences.confirm_owner_chat(chat_id=761298341, chat_type="private")
        cls.preferences.enabled = True
        cls.preferences.save()
        cls.high = NotificationItem.record(
            preferences=cls.preferences, assessment=cls.scenario.h17_v2, alert=True,
        )
        cls.medium = NotificationItem.record(
            preferences=cls.preferences, assessment=cls.scenario.h18, alert=False,
        )
        cls.other = NotificationItem.record(
            preferences=cls.preferences, assessment=cls.scenario.orla_h17, alert=False,
        )
        cls.budget = NotificationEvent.record_budget(
            preferences=cls.preferences,
            exhaustion=BudgetExhaustionEvent.objects.create(period=cls.scenario.period),
        )

    def setUp(self):
        for target in ("socket.socket.connect", "socket.getaddrinfo", "notifications.config._read_token"):
            self.enterContext(patch(target, side_effect=AssertionError("Unexpected external access")))

    def summary(self, *items, confirmed=()):
        cutoff = self.scenario.clock()
        return NotificationEvent.record_summary(
            preferences=self.preferences, local_date=cutoff.date(), cutoff_at=cutoff,
            items=items, confirmed_item_ids=confirmed,
        )

    def links(self, message):
        urls = re.findall(r"https?://\S+", message.text)
        self.assertTrue(urls)
        for url in urls:
            parts = urlsplit(url)
            self.assertEqual((parts.scheme, parts.netloc), ("https", HOST))
            self.assertEqual((parts.query, parts.fragment), ("", ""))
            self.assertTrue(resolve(parts.path).view_name)
        return urls

    def test_sender_contract_is_plain_text_private_and_disables_previews(self):
        summary = self.summary(self.high, self.medium, self.other)
        for event in (self.high.alert, summary, self.budget):
            with self.subTest(kind=event.kind), self.assertNoLogs("notifications"):
                message = NotificationMessage(event)
                self.assertLessEqual(len(message.text), 1024)
                self.assertNotIn(message.text, repr(message))
                self.assertNotIn(HOST, str(message))
                self.assertNotIn("761298341", message.text)
                self.assertNotIn(self.scenario.bruma.name, message.text)
                parameters = message.send_parameters()
                self.assertEqual(set(parameters), {"text", "link_preview_options"})
                self.assertEqual(parameters["text"], message.text)
                self.assertEqual(parameters["link_preview_options"], {"is_disabled": True})
                parameters["link_preview_options"]["is_disabled"] = False
                self.assertIs(message.send_parameters()["link_preview_options"]["is_disabled"], True)
                self.links(message)

    def test_free_text_unknown_events_and_empty_summaries_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "^A notification event is required[.]$"):
            NotificationMessage("https://untrusted.example/")
        with self.assertRaisesRegex(ValueError, "^Unknown notification type[.]$"):
            NotificationMessage(NotificationEvent(kind="unknown"))
        cutoff = self.scenario.clock()
        empty = NotificationEvent.objects.create(
            scope=self.preferences, recipient=self.preferences.confirmed_recipient, kind=EventKind.SUMMARY,
            cutoff_at=cutoff, local_date=cutoff.date(), time_zone=self.preferences.time_zone,
        )
        with self.assertRaisesRegex(ValueError, "at least one change"):
            NotificationMessage(empty)

    def test_untrusted_fields_cannot_change_text_or_add_links(self):
        summary = self.summary(self.high, self.medium)
        before = [NotificationMessage(event) for event in (self.high.alert, summary)]
        marker = "fictional_" + token_urlsafe(24)
        external = f"https://untrusted.example/?token={marker}"
        hostile = f"<b>[open]({external})</b>\n\u202e@owner & _* # + = | ` ~ 🔐 " + "x" * 8000
        item = self.high
        self.scenario.bruma.name = f"Company & <test> {marker}"
        self.scenario.bruma.save(update_fields=["name"])
        Resource.objects.filter(pk=item.resource_id).update(path=hostile)
        Observation.objects.filter(pk=item.assessment.observation_id).update(name=hostile, publisher=hostile)
        Provenance.objects.filter(pk=item.assessment.provenance_id).update(url=external, provider_id=marker)
        result = dict(item.assessment.result, description=hostile, risk_evidence=[hostile], uncertainties=[hostile])
        Assessment.objects.filter(pk=item.assessment_id).update(result=result, model=marker)
        for index, event in enumerate((self.high.alert, summary)):
            message = NotificationMessage(NotificationEvent.objects.get(pk=event.pk))
            self.assertEqual(message, before[index])
            self.assertFalse(marker in message.text or "untrusted.example" in message.text)
            self.assertNotIn(item.evidence_version, message.text)
            self.assertEqual(len(self.links(message)), 1)

    def test_invalid_ratings_are_rejected_without_echoing_input(self):
        summary = self.summary(self.high)
        original = self.high.assessment.result
        for field in ("priority", "confidence"):
            Assessment.objects.filter(pk=self.high.assessment_id).update(
                result={**original, field: "high\nhttps://untrusted.example/"},
            )
            for event in (self.high.alert, summary):
                with self.assertRaisesRegex(ValueError, "^Invalid assessment rating[.]$"):
                    NotificationMessage(NotificationEvent.objects.get(pk=event.pk))

    def test_invalid_origin_and_unsafe_identifiers_cannot_supply_a_destination(self):
        summary = self.summary(self.medium)
        for origin in ("", "https://untrusted.example", ORIGIN + "@untrusted.example", ORIGIN + "/?next=bad"):
            with self.settings(TELEGRAM_PRIVATE_ORIGIN=origin):
                for event in (self.high.alert, summary, self.budget):
                    with self.assertRaises(ImproperlyConfigured):
                        NotificationMessage(event)
        ids = {"company_id": self.high.company_id, "resource_id": self.high.resource_id,
               "assessment_id": self.high.assessment_id}
        for value in (False, True, 0, -1, 2**63, "1", "//untrusted.example", "1?next=bad", "1\n2"):
            with self.assertRaises(ValueError):
                inbox_link(value)
            for key in ids:
                with self.assertRaises(ValueError):
                    assessment_link(**{**ids, key: value})

    def test_summary_separates_companies_priorities_and_frozen_receipts(self):
        alert = self.high.alert
        alert.status = DeliveryStatus.SENT
        alert.save(update_fields=["status"])
        summary = self.summary(self.medium, self.other, self.high, confirmed=[self.high.pk])
        with self.assertNumQueries(1):
            message = NotificationMessage(summary)
        self.assertEqual(self.links(message), [inbox_link(self.high.company_id), inbox_link(self.other.company_id)])
        self.assertIn(f"Company #{self.high.company_id} · 2 changes · 1 already alerted", message.text)
        self.assertIn(f"Company #{self.other.company_id} · 1 change", message.text)
        self.assertIn("High priority · Low confidence · Already alerted", message.text)
        self.assertIn("Medium priority · High confidence · New", message.text)
        self.assertLess(message.text.index("High priority"), message.text.index("Medium priority"))
        self.assertEqual(message.text.count("Already alerted"), 1)

    def test_late_receipt_does_not_change_the_summary(self):
        alert = self.high.alert
        alert.status = DeliveryStatus.UNCERTAIN
        alert.save(update_fields=["status"])
        summary = self.summary(self.high)
        before = NotificationMessage(summary)
        self.assertNotIn("already alerted", before.text.lower())
        alert.status = DeliveryStatus.SENT
        alert.save(update_fields=["status"])
        self.assertEqual(NotificationMessage(summary), before)

    def new_items(self, query, count):
        now = self.scenario.clock()
        references = [make_reference(f"Fictional-{number}", now) for number in range(count)]
        observations = record_page(query, references, now)
        return [
            NotificationItem.record(
                preferences=self.preferences, assessment=create_assessment(obs, priority="medium", at=now),
                alert=False,
            )
            for obs in observations.values()
        ]

    def test_long_summary_keeps_totals_and_an_intact_inbox_link(self):
        query = self.high.assessment.observation.search_run_query.company_query
        items = self.new_items(query, 24)
        message = NotificationMessage(self.summary(*items))
        self.assertLessEqual(len(message.text), MAX_MESSAGE_LENGTH)
        self.assertIn("24 changes", message.text)
        self.assertNotIn("Resource #", message.text)
        self.assertEqual(self.links(message), [inbox_link(self.high.company_id)])

    def test_many_companies_fall_back_to_global_totals_without_partial_sections(self):
        items = []
        for number in range(16):
            query = create_company_query(f"Fictional {number}", f"fictional-{number}.example")
            items.extend(self.new_items(query, 1))
        message = NotificationMessage(self.summary(*items))
        self.assertLessEqual(len(message.text), MAX_MESSAGE_LENGTH)
        self.assertIn("16 companies · 16 changes", message.text)
        self.assertNotIn("Company #", message.text)
        self.assertEqual(self.links(message), [directory_link()])

    def test_global_budget_has_no_company_target(self):
        with self.assertNumQueries(0):
            message = NotificationMessage(self.budget)
        self.assertIn("Analysis budget exhausted", message.text)
        self.assertNotIn("Company #", message.text)
        self.assertEqual(self.links(message), [ORIGIN + reverse("companies:list")])

    def authenticated_return(self, url):
        client = Client(enforce_csrf_checks=True, HTTP_HOST=HOST)
        path = urlsplit(url).path
        redirect = client.get(url, secure=True)
        self.assertEqual(redirect.status_code, 302)
        self.assertEqual(urlsplit(redirect.url).path, reverse("login"))
        self.assertEqual(parse_qs(urlsplit(redirect.url).query), {"next": [path]})
        login = client.get(redirect.url, secure=True)
        self.assertContains(login, f'name="next" value="{path}"')
        self.assertNotContains(login, self.scenario.bruma.name)
        self.assertNotContains(login, self.high.evidence_version)
        response = client.post(reverse("login"), {
            "username": self.owner.username, "password": self.password, "next": login.context["next"],
            "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
        }, secure=True, HTTP_ORIGIN=ORIGIN, follow=True)
        self.assertEqual(response.redirect_chain, [(path, 302)])
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(client.get(url, secure=True).status_code, 200)
        Session.objects.filter(session_key=client.session.session_key).update(
            expire_date=timezone.now() - timedelta(seconds=1),
        )
        expired = client.get(url, secure=True)
        self.assertEqual(expired.url, redirect.url)
        return response

    def test_alert_keeps_exact_historical_assessment_after_a_new_version_and_login(self):
        alert = self.high.alert
        message = NotificationMessage(alert)
        self.assertIn("Possible exposure", message.text)
        self.assertIn("High priority · Low confidence", message.text)
        url, = self.links(message)
        match = resolve(urlsplit(url).path)
        self.assertEqual(match.view_name, "inbox:assessment_detail")
        self.assertEqual(match.kwargs, {
            "pk": self.high.company_id, "resource_pk": self.high.resource_id, "assessment_pk": self.high.assessment_id,
        })
        query = self.high.assessment.observation.search_run_query.company_query
        now = self.scenario.clock.advance(timedelta(minutes=1))
        revised = replace(make_reference("H-17", now), size_bytes=340)
        observation = record_page(query, [revised], now)["H-17"]
        newest = create_assessment(observation, priority="critical", at=now)
        self.assertEqual(newest.resource_id, self.high.resource_id)
        self.assertEqual(NotificationMessage(NotificationEvent.objects.get(pk=alert.pk)), message)
        detail = self.authenticated_return(url)
        self.assertContains(detail, "Historical assessment")
        self.assertContains(detail, self.high.evidence_version)
        self.assertEqual(detail.context["assessment"].pk, self.high.assessment_id)
        self.assertNotContains(detail, newest.evidence_version)

    def test_each_summary_inbox_and_global_directory_return_after_login(self):
        summary = NotificationMessage(self.summary(self.high, self.other))
        for url, item in zip(self.links(summary), (self.high, self.other), strict=True):
            response = self.authenticated_return(url)
            self.assertTemplateUsed(response, "inbox/list.html")
            self.assertEqual(response.context["company"].pk, item.company_id)
        url, = self.links(NotificationMessage(self.budget))
        directory = self.authenticated_return(url)
        self.assertTemplateUsed(directory, "companies/list.html")
        self.assertContains(directory, self.scenario.bruma.name)
        self.assertContains(directory, self.scenario.orla.name)

    def test_original_h17_link_preserves_its_review_after_login(self):
        first = self.scenario.h17_v1
        url = assessment_link(company_id=self.scenario.bruma.pk, resource_id=first.resource_id, assessment_id=first.pk)
        self.assertEqual(resolve(urlsplit(url).path).kwargs["assessment_pk"], first.pk)
        response = self.authenticated_return(url)
        self.assertContains(response, first.evidence_version)
        self.assertContains(response, self.scenario.review.reason)
        self.assertNotContains(response, self.high.evidence_version)
