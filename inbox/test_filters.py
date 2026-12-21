from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode
from uuid import UUID

from django.http import QueryDict
from django.test import TestCase
from django.utils import timezone

from analysis.models import AssessmentReview, ReviewState
from companies.models import CompanyQuery, Source
from content.models import PermissionEvent
from content.permissions import record_decision

from .queries import inbox_page
from .test_fixtures import create_assessment, create_inbox_scenario, make_reference, record_page


class InboxFilterTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.scenario = create_inbox_scenario()
        cls.company = cls.scenario.bruma
        cls.query = cls.scenario.h17_v2.observation.search_run_query.company_query
        cls.now = cls.scenario.clock()

    def listing(self, **params):
        listing = inbox_page(self.company, QueryDict(urlencode(params)))
        self.assertTrue(listing.form.is_valid(), listing.form.errors)
        return listing

    def ids(self, **params):
        return [row.resource.pk for row in self.listing(**params).page]

    def test_blank_optional_controls_match_the_unfiltered_company_page(self):
        blank = self.ids(source="", priority="", review_state="", pending_permission="",
                         date_from="", date_to="", date_field="observation", order="-last_observed_at")
        self.assertEqual(len(blank), 4)
        self.assertEqual(blank, self.ids())

    def test_combined_filters_match_only_the_current_assessment_and_last_review(self):
        item = self.scenario.h17_v2
        for state in (ReviewState.IN_REVIEW, ReviewState.CONFIRMED):
            AssessmentReview.objects.create(
                assessment=item, reviewer=self.scenario.review.reviewer, state=state,
                reviewed_at=self.now, reason="Checked the fictional evidence.",
            )
        filters = dict(
            source=self.query.company_source_id, priority="high", review_state="confirmed",
            pending_permission="no", date_field="assessment", date_from="2026-12-20", date_to="2026-12-20",
        )
        row, = self.listing(**filters).page
        self.assertEqual((row.current_assessment, row.review_state), (item, ReviewState.CONFIRMED))
        for name, value in (
            ("priority", "medium"), ("review_state", "in_review"), ("pending_permission", "yes"),
        ):
            with self.subTest(name=name):
                self.assertEqual(self.ids(**{**filters, name: value}), [])
        self.assertEqual(self.ids(**{**filters, "date_from": "2026-12-21", "date_to": ""}), [])

    def test_unassessed_change_does_not_inherit_priority_review_or_date(self):
        prior = self.scenario.h17_v2
        record_page(self.query, [make_reference("H-17", self.now)], self.now)
        self.assertIn(prior.resource_id, self.ids())
        self.assertEqual(self.ids(priority="high"), [])
        self.assertEqual(self.ids(review_state="in_review"), [])
        self.assertEqual(set(self.ids(review_state="pending")), {
            self.scenario.unchanged.resource_id, self.scenario.h18.resource_id,
        })
        self.assertEqual(self.ids(date_field="assessment", date_from="2026-12-20"),
                         [self.scenario.h18.resource_id])

    def test_pending_permission_is_independent_of_review_and_tracks_decisions(self):
        request = self.scenario.pending_request
        self.assertEqual(self.ids(pending_permission="yes"), [request.resource_id])
        self.assertEqual(self.ids(pending_permission="yes", review_state="pending"), [])
        self.assertNotIn(request.resource_id, self.ids(pending_permission="no"))
        record_decision(company_id=self.company.pk, request_id=request.pk,
                        action=PermissionEvent.Action.ONCE, decision_id=UUID(int=31))
        self.assertEqual(self.ids(pending_permission="yes"), [])
        self.assertIn(request.resource_id, self.ids(pending_permission="no"))

    def test_source_is_company_scoped_even_for_identical_references_and_disabled_sources(self):
        other = self.scenario.orla_h17
        foreign = other.resource.company_source_id
        rejected = inbox_page(self.company, {"source": str(foreign)})
        self.assertIn("source", rejected.form.errors)
        self.assertIsNone(rejected.page)
        self.assertEqual(self.ids(priority="low"), [self.scenario.unchanged.resource_id])
        orla = inbox_page(self.scenario.orla, {"priority": "low", "source": str(foreign)})
        self.assertEqual([row.resource.pk for row in orla.page], [other.resource_id])

        source = self.company.sources.create(source=Source.GITHUB, enabled=False)
        query = source.queries.create(kind=CompanyQuery.Kind.LITERAL, original_text="Fictional")
        observed = record_page(query, [make_reference("H-17", self.now)], self.now)["H-17"]
        self.assertEqual(self.ids(source=source.pk), [observed.resource_id])
        self.assertNotIn(observed.resource_id, self.ids(source=self.query.company_source_id))

    @timezone.override("America/New_York")
    def test_inclusive_utc_day_uses_midnight_and_excludes_next_midnight(self):
        start = datetime(2026, 12, 21, tzinfo=UTC)
        stop = start + timedelta(days=1)
        ids = []
        for i, instant in enumerate((start - timedelta(microseconds=1), start,
                                     stop - timedelta(microseconds=1), stop)):
            code = f"Edge-{i}"
            observation = record_page(self.query, [make_reference(code, self.now)], instant)[code]
            create_assessment(observation, priority="critical", at=instant)
            ids.append(observation.resource_id)
        for field in ("observation", "assessment"):
            with self.subTest(field=field):
                listing = self.listing(date_field=field, date_from="2026-12-21", date_to="2026-12-21")
                self.assertEqual([row.resource.pk for row in listing.page], [ids[2], ids[1]])
                self.assertEqual(listing.form.cleaned_data["start_utc"], start)
                self.assertEqual(listing.form.cleaned_data["stop_utc"], stop)
                for name in ("date_from", "date_to"):
                    self.assertIn("UTC", listing.form[name].label)
        self.assertEqual(self.ids(date_from="2026-12-22"), [ids[3]])
        self.assertEqual(self.ids(date_to="2026-12-20", priority="critical"), [ids[0]])

    def test_last_observation_and_current_assessment_have_different_dates(self):
        stable = self.scenario.unchanged
        self.assertEqual(self.ids(date_field="assessment", date_to="2026-12-19"), [stable.resource_id])
        self.assertEqual(self.ids(date_field="observation", date_to="2026-12-19"), [])
        self.assertEqual(self.ids(date_from="2026-12-20", priority="low"), [stable.resource_id])

    def test_unknown_repeated_and_invalid_parameters_never_fall_back_to_all_rows(self):
        for query in (
            "source=unknown", "priority=urgent", "review_state=approved", "pending_permission=maybe",
            "date_field=published", "date_from=2026-02-29", "date_to=9999-12-31",
            "date_from=2026-12-21&date_to=2026-12-20", "order=company_source__company",
            "page=0", "page=-1", "page=1.0", "page=1.5", "page=last", "page=", "page=1&page=2",
            "company=2", "priority=high&priority=", "priority=low&unexpected=1",
        ):
            with self.subTest(query=query):
                listing = inbox_page(self.company, QueryDict(query))
                self.assertTrue(listing.form.errors)
                self.assertIsNone(listing.page)
                self.assertIsNone(listing.previous_query)
                self.assertIsNone(listing.next_query)

    def test_empty_first_page_is_valid_and_missing_pages_do_not_return_other_rows(self):
        listing = self.listing(priority="critical")
        self.assertEqual(list(listing.page), [])
        self.assertEqual(listing.page.paginator.count, 0)
        self.assertIsNone(listing.next_query)
        self.assertIsNone(listing.previous_query)
        for params in ({"page": "2"}, {"page": "2", "priority": "critical"}):
            missing = inbox_page(self.company, params)
            self.assertTrue(missing.form.non_field_errors())
            self.assertIsNone(missing.page)

    def test_allowed_sort_orders_keep_missing_assessments_last(self):
        high, medium, low, missing = (
            self.scenario.h17_v2.resource_id, self.scenario.h18.resource_id,
            self.scenario.unchanged.resource_id, self.scenario.unassessed.resource_id,
        )
        observation = record_page(self.query, [make_reference("New", self.now)], self.now)["New"]
        critical = create_assessment(observation, priority="critical", at=self.now + timedelta(seconds=1))
        new = critical.resource_id
        tied = sorted([high, medium, low, missing])
        self.assertEqual(self.ids(), [new, *tied])
        self.assertEqual(self.ids(order="-last_observed_at"), [new, *tied])
        self.assertEqual(self.ids(order="last_observed_at"), [*tied, new])
        self.assertEqual(self.ids(order="assessed_at"), [low, high, medium, new, missing])
        self.assertEqual(self.ids(order="-assessed_at"), [new, medium, high, low, missing])
        self.assertEqual(self.ids(order="-priority"), [new, high, medium, low, missing])

    def test_tied_pages_keep_all_filters_both_ways_and_only_load_one_slice(self):
        observations = record_page(
            self.query, [make_reference(f"T-{i}", self.now) for i in range(26)], self.now,
        )
        expected = [self.scenario.h18.resource_id]
        for item in observations.values():
            expected.append(create_assessment(item, priority="medium", at=self.now).resource_id)
        params = dict(
            source=str(self.query.company_source_id), priority="medium", review_state="pending",
            pending_permission="no", date_field="assessment", date_from="2026-12-20",
            date_to="2026-12-20", order="-assessed_at",
        )
        # Source validation, count, and four batched reads on either page.
        with self.assertNumQueries(6):
            first = self.listing(**params)
        self.assertEqual(len(first.page), 25)
        self.assertIsNone(first.previous_query)
        self.assertEqual(QueryDict(first.next_query).dict(), {**params, "page": "2"})
        with self.assertNumQueries(6):
            second = inbox_page(self.company, QueryDict(first.next_query))
        self.assertEqual(len(second.page), 2)
        self.assertIsNone(second.next_query)
        self.assertEqual(QueryDict(second.previous_query).dict(), {**params, "page": "1"})
        self.assertEqual([row.resource.pk for row in (*first.page, *second.page)], sorted(expected))
        back = inbox_page(self.company, QueryDict(second.previous_query))
        self.assertEqual(list(back.page), list(first.page))
