from secrets import token_urlsafe
from urllib.parse import parse_qs, urlencode, urlsplit

from django.db import connection
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.html import escape

from analysis.models import AssessmentReview, ReviewState
from companies.models import Company

from .test_fixtures import create_inbox_scenario, make_reference, record_page


class InboxViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.scenario = create_inbox_scenario()
        cls.company = cls.scenario.bruma
        cls.owner = cls.scenario.review.reviewer
        cls.query = cls.scenario.h17_v2.observation.search_run_query.company_query
        cls.url = reverse("inbox:list", args=[cls.company.pk])
        cls.missing_url = reverse("inbox:list", args=[cls.scenario.orla.pk + 1])

    def setUp(self):
        self.client.force_login(self.owner)

    def test_anonymous_redirect_preserves_filters_without_looking_up_the_company(self):
        anonymous = Client()
        for path in (self.url, self.missing_url):
            target = f"{path}?priority=high&order=-assessed_at"
            with self.subTest(path=path), self.assertNumQueries(0):
                response = anonymous.get(target)
                self.assertEqual(response.status_code, 302)
                self.assertIn("no-store", response.headers["Cache-Control"])
                location = urlsplit(response.url)
                self.assertEqual(location.path, reverse("login"))
                self.assertEqual(parse_qs(location.query), {"next": [target]})
                self.assertEqual(response.content, b"")
            login = anonymous.get(response.url)
            self.assertContains(login, f'name="next" value="{escape(target)}"')
            for private_value in (self.company.name, "H-17.pdf", "GrayHatWarfare", "Pending review"):
                self.assertNotContains(login, private_value)

    def test_sign_in_returns_to_the_filtered_inbox(self):
        password = token_urlsafe(32)
        self.owner.set_password(password)
        self.owner.save(update_fields=["password"])
        client = Client(enforce_csrf_checks=True)
        target = f"{self.url}?priority=high&review_state=pending"
        login = client.get(target, follow=True)
        response = client.post(reverse("login"), {
            "username": self.owner.username, "password": password, "next": login.context["next"],
            "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
        }, follow=True)
        self.assertEqual(response.redirect_chain, [(target, 302)])
        self.assertContains(response, "H-17.pdf")
        self.assertNotContains(response, "H-18.pdf")

    def test_company_links_to_private_inbox_and_existing_inventory_history(self):
        self.assertEqual(self.url, f"/companies/{self.company.pk}/inbox/")
        detail = reverse("companies:detail", args=[self.company.pk])
        self.assertContains(self.client.get(detail), f'<a href="{self.url}">Inbox</a>', html=True)
        response = self.client.get(self.url)
        self.assertTemplateUsed(response, "inbox/list.html")
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertContains(response, f'<a href="{detail}">{self.company.name}</a>', html=True)
        history = reverse("companies:inventory_detail", args=[self.company.pk, self.scenario.h17_v2.resource_id])
        self.assertContains(response, f'<a href="{history}">H-17.pdf</a>', count=1, html=True)
        self.assertEqual(self.client.get(history).status_code, 200)
        for text in ("GrayHatWarfare", "Last observed 2026-12-20 16:40:00 UTC", "High priority",
                     "Low confidence", "Assessed 2026-12-20 16:41:00 UTC", "Reference only", "1 pending"):
            self.assertContains(response, text)
        self.assertContains(response, "<td>Pending review</td>", count=3, html=True)
        self.assertContains(response, "<td>Not assessed</td>", count=1, html=True)
        for omitted in (self.scenario.review.reason, self.scenario.pending_request.reason,
                        self.scenario.h17_v2.provenance.url, self.scenario.h17_v2.result["description"]):
            self.assertNotContains(response, omitted)

    def test_human_decision_only_appears_for_the_reviewed_version(self):
        item = self.scenario.h17_v2
        AssessmentReview.objects.create(
            assessment=item, reviewer=self.owner, state=ReviewState.CONFIRMED,
            reason="Checked the fictional evidence.", reviewed_at=self.scenario.clock(),
        )
        response = self.client.get(self.url, {"review_state": "confirmed"})
        self.assertContains(response, "H-17.pdf")
        self.assertContains(response, "<td>Confirmed exposure<br><small>2026-12-20 16:45:00 UTC</small></td>",
                            html=True)
        now = self.scenario.clock()
        record_page(self.query, [make_reference("H-17", now)], now)
        changed = self.client.get(self.url)
        self.assertContains(changed, "Current version not assessed")
        self.assertContains(changed, "Earlier assessment on file")
        self.assertNotContains(changed, "High priority")
        self.assertNotContains(changed, "Confirmed exposure<br>")
        self.assertContains(changed, "<td>Not assessed</td>", count=2, html=True)

    def test_identical_references_cannot_cross_company_boundaries(self):
        other = self.scenario.orla
        other_item = self.scenario.orla_h17
        other_history = reverse("companies:inventory_detail", args=[other.pk, other_item.resource_id])
        local = self.client.get(self.url)
        self.assertNotContains(local, other.name)
        self.assertNotContains(local, other_history)
        foreign = self.client.get(reverse("inbox:list", args=[other.pk]))
        self.assertContains(foreign, f'<a href="{other_history}">H-17.pdf</a>', html=True)
        self.assertContains(foreign, "Low priority")
        for text in (self.company.name, "H-18.pdf", "High priority", "1 pending"):
            self.assertNotContains(foreign, text)
        rejected = self.client.get(self.url, {"source": other_item.resource.company_source_id})
        self.assertContains(rejected, '<p role="alert">')
        self.assertNotContains(rejected, "<table")

    def test_filter_controls_and_pagination_preserve_the_selected_subset(self):
        now = self.scenario.clock()
        record_page(self.query, [make_reference(f"T-{i:02}", now) for i in range(26)], now)
        params = {
            "source": self.query.company_source_id, "pending_permission": "no",
            "date_field": "observation", "date_from": "2026-12-20", "date_to": "2026-12-20",
            "order": "last_observed_at",
        }
        first = self.client.get(self.url, params)
        self.assertContains(first, f'<form method="get" action="{self.url}">')
        for name in (*params, "priority", "review_state"):
            self.assertContains(first, f'name="{name}"')
        self.assertContains(first, "From (UTC, inclusive)")
        self.assertContains(first, "Through (UTC, inclusive)")
        self.assertContains(first, "Page 1 of 2")
        self.assertContains(first, "H-17.pdf")
        self.assertNotContains(first, "H-19.pdf")
        self.assertNotContains(first, "T-25.pdf")
        next_url = f"{self.url}?{urlencode({**params, 'page': 2})}"
        self.assertContains(first, f'<a rel="next" href="{escape(next_url)}">Next</a>', html=True)
        second = self.client.get(next_url)
        self.assertContains(second, "Page 2 of 2")
        self.assertContains(second, "T-25.pdf")
        self.assertNotContains(second, "H-17.pdf")
        self.assertNotContains(second, 'rel="next"')
        self.assertContains(second, '<option value="no" selected>No</option>', html=True)
        previous_url = f"{self.url}?{urlencode({**params, 'page': 1})}"
        self.assertContains(second, f'<a rel="prev" href="{escape(previous_url)}">Previous</a>', html=True)
        self.assertContains(self.client.get(previous_url), "H-17.pdf")

    def test_empty_inbox_and_no_matches_offer_different_next_steps(self):
        empty = Company.objects.create(name="Empty Orchard")
        response = self.client.get(reverse("inbox:list", args=[empty.pk]))
        self.assertContains(response, "No references recorded.")
        self.assertContains(response, reverse("companies:inventory", args=[empty.pk]))
        filtered = self.client.get(self.url, {"priority": "critical"})
        self.assertContains(filtered, "No references match these filters.")
        self.assertContains(filtered, f'<a href="{self.url}">Show all references</a>', html=True)
        self.assertNotContains(filtered, '<p role="alert">')

    def test_invalid_filters_and_pages_show_errors_without_results(self):
        for params, error in (
            ({"date_from": "2026-12-21", "date_to": "2026-12-20"}, "The end date must be on or after"),
            ({"page": 2}, "This inbox page does not exist."),
            ({"priority": ["high", ""]}, "Specify each inbox parameter only once."),
        ):
            with self.subTest(params=params):
                response = self.client.get(self.url, params)
                self.assertContains(response, '<p role="alert">')
                self.assertContains(response, error)
                self.assertContains(response, f'<a href="{self.url}">Clear filters</a>', html=True)
                for text in ("<table", "H-17.pdf", "No references match", 'aria-label="Inbox pages"'):
                    self.assertNotContains(response, text)

    def test_company_reference_and_filter_errors_are_autoescaped(self):
        markup = '<script>alert("fictional")</script>'
        self.company.name = f"Company & {markup}"
        self.company.save(update_fields=["name"])
        resource = self.scenario.unassessed.resource
        resource.path = f"Reference & {markup}"
        resource.save(update_fields=["path"])
        response = self.client.get(self.url)
        self.assertContains(response, str(escape(self.company.name)))
        self.assertContains(response, str(escape(resource.path)))
        self.assertNotContains(response, markup)
        invalid = self.client.get(self.url, {"priority": markup})
        self.assertContains(invalid, '<p role="alert">')
        self.assertNotContains(invalid, markup)

    def test_missing_company_is_not_found_after_login(self):
        self.assertEqual(self.client.get(self.missing_url).status_code, 404)

    def test_only_safe_methods_can_read_and_neither_writes(self):
        for method in ("GET", "HEAD"):
            with self.subTest(method=method), CaptureQueriesContext(connection) as queries:
                response = self.client.generic(method, self.url)
                self.assertEqual(response.status_code, 200)
                self.assertIn("no-store", response.headers["Cache-Control"])
                if method == "HEAD":
                    self.assertEqual(response.content, b"")
            # Django streams the source choices through a PostgreSQL cursor.
            for query in queries:
                sql = query["sql"]
                if sql.startswith("DECLARE "):
                    self.assertIn(" FOR SELECT ", sql)
                else:
                    self.assertEqual(sql.split()[0], "SELECT")
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            with self.subTest(method=method):
                response = self.client.generic(method, self.url)
                self.assertEqual(response.status_code, 405)
                self.assertEqual(response.headers["Allow"], "GET, HEAD")
                self.assertNotContains(response, "H-17.pdf", status_code=405)
