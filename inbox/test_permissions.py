from uuid import uuid4

from django.test import Client, TestCase
from django.urls import reverse
from procrastinate.contrib.django.models import ProcrastinateJob

from analysis.models import AnalysisAttempt, AnalysisJob
from content.downloads import _RECORD_PREFIX
from content.models import (
    ContentRequest, DownloadAttempt, DownloadHop, PageDecision, PermissionEvent, ServerReview,
)
from content.pages import decide_pages
from content.permissions import record_decision, revoke_permission
from content.services import request_content
from jobs.models import Job

from .test_fixtures import create_inbox_scenario


class InboxPermissionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.scenario = create_inbox_scenario()
        cls.company = cls.scenario.bruma
        cls.item = cls.scenario.pending_request
        cls.url = reverse("inbox:list", args=[cls.company.pk])

    def setUp(self):
        self.client.force_login(self.scenario.review.reviewer)

    def new_request(self, assessment):
        return ContentRequest.objects.create(
            company=assessment.resource.company_source.company, resource=assessment.resource,
            provenance=assessment.provenance, reason="Fictional request for review.",
            requested_at=self.scenario.clock(),
        )

    def count_pages(self, item, count=10):
        attempt = item.downloads.create(state=DownloadAttempt.State.COMPLETE, checkpoint=b"")
        return PageDecision.objects.create(attempt=attempt, page_count=count, sha256="a" * 64)

    def decide(self, item, action):
        return record_decision(
            company_id=item.company_id, request_id=item.pk, action=action, decision_id=uuid4(),
        )

    def permission_url(self, item):
        return reverse("companies:permission", args=[item.company_id, item.pk]) + "?origin=1"

    def pages_url(self, item, decision):
        return reverse("companies:pages", args=[item.company_id, item.pk, decision.pk])

    def snapshot(self):
        return {
            model: list(model.objects.order_by("pk").values_list())
            for model in (ContentRequest, PermissionEvent, DownloadAttempt, DownloadHop, PageDecision,
                          Job, AnalysisJob, AnalysisAttempt, ProcrastinateJob)
        }

    def assert_unchanged(self, before):
        after = self.snapshot()
        for model in before:
            self.assertTrue(before[model] == after[model], f"Unexpected changes to {model.__name__}")

    def test_ten_pages_and_permission_links_open_existing_controls_without_mutations(self):
        self.decide(self.item, PermissionEvent.Action.ONCE)
        decision = self.count_pages(self.item)
        # A separate queued request makes the check sensitive to changes to existing jobs.
        other = self.scenario.h18
        queued = request_content(
            company=self.company, resource=other.resource, provenance=other.provenance,
            reason="Fictional queued request.",
        )
        before = self.snapshot()
        self.assertTrue(before[ProcrastinateJob])
        response = self.client.get(self.url)
        self.assert_unchanged(before)
        self.assertTemplateUsed(response, "inbox/permissions.html")
        self.assertContains(response, "Awaiting page decision")
        self.assertContains(response, "Requested 2026-12-20 16:42:00 UTC")
        self.assertContains(response, f'href="#request-{self.item.pk}"')
        permission = self.permission_url(self.item)
        pages = self.pages_url(self.item, decision)
        self.assertContains(response, f'href="{permission}"')
        self.assertContains(response, f'href="{pages}">Review 10 pages</a>')
        for value in (self.permission_url(queued), self.item.reason, self.item.provenance.url,
                      decision.sha256, "Allow once", "Save page decision", 'name="selection"'):
            self.assertNotContains(response, value)
        self.assertEqual(self.client.head(self.url).status_code, 200)
        self.assertEqual(self.client.post(self.url, {"action": "all"}).status_code, 405)
        self.assertContains(self.client.get(permission), "Permission history")
        self.assertContains(self.client.get(pages), "Save page decision")
        self.assert_unchanged(before)

    def test_selected_pages_do_not_reopen_when_the_new_attempt_needs_permission(self):
        decision = self.count_pages(self.item)
        selected = decide_pages(
            company_id=self.company.pk, request_id=self.item.pk, decision_id=decision.pk,
            action=PageDecision.Action.SELECT, selection="2, 5-7",
        )
        selected.refetch.state = DownloadAttempt.State.WAITING
        selected.refetch.save(update_fields=["state"])
        before = self.snapshot()
        response = self.client.get(self.url, {"pending_permission": "yes"})
        self.assertContains(response, "Awaiting download permission")
        self.assertNotContains(response, self.pages_url(self.item, decision))
        self.assertContains(response, self.permission_url(self.item))
        self.assertContains(self.client.get(self.permission_url(self.item)), "Permission history")
        self.assert_unchanged(before)

    def test_identical_references_in_two_companies_and_mismatched_provenance(self):
        local = self.new_request(self.scenario.h17_v2)
        other = self.new_request(self.scenario.orla_h17)
        local_pages = self.count_pages(local)
        foreign_pages = self.count_pages(other, 11)
        response = self.client.get(self.url)
        self.assertContains(response, self.pages_url(local, local_pages))
        self.assertNotContains(response, self.pages_url(other, foreign_pages))
        self.assertNotContains(response, self.permission_url(other))
        self.assertNotContains(response, "Review 11 pages")
        foreign = self.client.get(reverse("inbox:list", args=[other.company_id]))
        self.assertContains(foreign, self.pages_url(other, foreign_pages))
        self.assertNotContains(foreign, self.permission_url(local))
        for path in (
            reverse("companies:permission", args=[self.company.pk, other.pk]),
            reverse("companies:pages", args=[self.company.pk, local.pk, foreign_pages.pk]),
        ):
            self.assertEqual(self.client.get(path).status_code, 404)
        ContentRequest.objects.filter(pk=local.pk).update(provenance=other.provenance)
        response = self.client.get(self.url)
        self.assertNotContains(response, self.permission_url(local))
        self.assertNotContains(response, self.pages_url(local, local_pages))

    def test_rejection_hides_even_an_undecided_page_request(self):
        decision = self.count_pages(self.item)
        self.decide(self.item, PermissionEvent.Action.REJECT)
        response = self.client.get(self.url)
        self.assertContains(response, "Request rejected")
        self.assertContains(response, "No pending requests on this page.")
        self.assertContains(response, self.permission_url(self.item))
        self.assertNotContains(response, self.pages_url(self.item, decision))
        self.assertNotContains(response, "Standing permission revoked")
        self.assertContains(self.client.get(self.permission_url(self.item)), "Request rejected.")
        self.assertNotContains(self.client.get(self.url, {"pending_permission": "yes"}), "H-19.pdf")

    def test_revocation_is_history_and_does_not_cancel_a_separate_page_wait(self):
        ServerReview.objects.create(
            company=self.company, hostname="archive.example", classification=ServerReview.Classification.THIRD_PARTY,
            reviewed_at=self.scenario.clock(), evidence="Fictional third-party host.",
        )
        grant = self.decide(self.item, PermissionEvent.Action.STANDING)
        revoke_permission(company_id=self.company.pk, grant_id=grant.pk)
        response = self.client.get(self.url)
        self.assertContains(response, "Standing permission revoked")
        self.assertNotContains(response, "Request rejected")
        self.assertContains(response, "No pending requests on this page.")
        self.assertContains(self.client.get(self.permission_url(self.item)), "Awaiting an owner decision.")
        decision = self.count_pages(self.item)
        response = self.client.get(self.url, {"pending_permission": "yes"})
        self.assertContains(response, "Standing permission revoked")
        self.assertContains(response, self.pages_url(self.item, decision))
        self.assertContains(response, "1 pending")

    def test_origin_and_size_waits_follow_filters_and_the_latest_attempt(self):
        item = self.new_request(self.scenario.h17_v2)
        item.downloads.create(
            state=DownloadAttempt.State.WAITING,
            checkpoint=_RECORD_PREFIX + b'{"workflow":{"cause":"size_decision_required","text":"private marker"}}',
        )
        response = self.client.get(self.url)
        self.assertContains(response, "Awaiting download permission", count=1)
        self.assertContains(response, "Awaiting size approval", count=1)
        self.assertNotContains(response, "private marker")
        filtered = self.client.get(self.url, {"priority": "high"})
        self.assertContains(filtered, self.permission_url(item))
        self.assertNotContains(filtered, self.permission_url(self.item))
        self.assertNotContains(self.client.get(self.url, {"page": 99}), "Pending requests")
        item.downloads.create(state=DownloadAttempt.State.COMPLETE, checkpoint=b"")
        self.assertNotContains(self.client.get(self.url), self.permission_url(item))
        item.downloads.create(state=DownloadAttempt.State.WAITING, checkpoint=b"fictional destination")
        response = self.client.get(self.url)
        self.assertContains(response, "Awaiting download permission", count=2)
        self.assertNotContains(response, "Awaiting size approval")
        self.assertNotContains(response, "fictional destination")

    def test_anonymous_visitors_see_no_requests(self):
        self.count_pages(self.item)
        anonymous = Client().get(self.url)
        self.assertRedirects(anonymous, f"{reverse('login')}?next={self.url}")
        self.assertEqual(anonymous.content, b"")

    def test_discarded_pages_leave_the_inbox(self):
        decision = self.count_pages(self.item)
        decide_pages(company_id=self.company.pk, request_id=self.item.pk, decision_id=decision.pk,
                     action=PageDecision.Action.DISCARD)
        response = self.client.get(self.url)
        self.assertNotContains(response, self.pages_url(self.item, decision))
        self.assertContains(response, "No pending requests on this page.")
