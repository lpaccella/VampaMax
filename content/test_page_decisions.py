from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import connection, connections
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse

from .downloads import create_attempt
from .models import DownloadAttempt, PageDecision
from .pages import decide_pages, run_page_attempt
from .permissions import revoke_permission
from .test_download_limits import Body
from .test_permissions import GUIDE, decide, request_for
from .test_requests import inventory_sample


class PageDecisionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.item = request_for(inventory_sample("Fictional Guides", [GUIDE]), 0)
        cls.other = request_for(inventory_sample("Fictional Books", [GUIDE]), 0)
        cls.owner = get_user_model().objects.create_user("test-owner")

    def setUp(self):
        self.attempt = create_attempt(company_id=self.item.company_id, request_id=self.item.pk)
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.contacts = 0
        self.process = AsyncMock()
        self.client = Client(enforce_csrf_checks=True)

    def transfer(self, count, attempt=None, size=48):
        async def inspect(response):
            self.assertTrue(Path(response.file.name).exists())
            self.assertEqual(len(response.file.read()), size)
            return SimpleNamespace(cause="ready", page_count=count)

        @asynccontextmanager
        async def local_response(url, *, authorize_contact, deadline):
            self.assertTrue(await authorize_contact(url))
            self.contacts += 1
            yield Body(size, size)

        with patch("content.downloads.open_download", local_response), patch(
            "content.temporary.TemporaryFile",
            side_effect=lambda mode: NamedTemporaryFile(mode, dir=self.directory.name),
        ):
            try:
                return async_to_sync(run_page_attempt)(
                    company_id=self.item.company_id, attempt_id=attempt or self.attempt.pk,
                    inspect_pages=inspect, process_pages=self.process,
                )
            finally:
                self.assertEqual(list(Path(self.directory.name).iterdir()), [])

    def waiting(self, count, permission="once"):
        self.grant = decide(self.item, permission)
        self.assertEqual(self.transfer(count), "awaiting_pages")
        self.process.assert_not_awaited()
        review = PageDecision.objects.get(attempt=self.attempt)
        self.assertEqual((review.action, review.page_count, review.refetch_id), ("pending", count, None))
        self.assertEqual(review.attempt.request.provenance, self.item.provenance)
        return review

    def choose(self, review, action, selection="", ocr=False):
        return decide_pages(company_id=self.item.company_id, request_id=self.item.pk, decision_id=review.pk,
                            action=action, selection=selection, ocr_if_needed=ocr)

    def test_nine_continues_on_original_download_only_after_permission(self):
        self.assertEqual(self.transfer(9), "waiting")
        self.assertEqual(self.contacts, 0)
        decide(self.item, "once")
        self.assertEqual(self.transfer(9), "complete")
        self.process.assert_awaited_once()
        self.assertEqual(list(self.process.await_args.args[1].pages()), list(range(1, 10)))
        self.assertFalse(PageDecision.objects.exists())
        self.assertEqual(self.contacts, 1)

    def test_ten_selection_and_fresh_permission_before_contact(self):
        review = self.waiting(10)
        chosen = self.choose(review, "select", "4, 2", True)
        replay = self.choose(review, "select", "2,4,4", True)
        self.assertEqual((chosen.ranges, replay.refetch_id), ([[2, 2], [4, 4]], chosen.refetch_id))
        self.assertEqual(DownloadAttempt.objects.count(), 2)
        self.assertEqual(self.transfer(10, chosen.refetch_id), "waiting")
        self.assertEqual(self.contacts, 1)
        self.assertEqual(self.grant.effects.count(), 1)
        self.process.assert_not_awaited()
        new_grant = decide(self.item, "once")
        self.assertEqual(self.transfer(10, chosen.refetch_id), "complete")
        scope = self.process.await_args.args[1]
        self.assertEqual(list(scope.pages()), [2, 4])
        self.assertTrue(scope.ocr_if_needed)
        self.assertEqual((new_grant.effects.count(), self.contacts), (1, 2))

    def test_eleven_all_respects_revocation_and_ocr_choice(self):
        chosen = self.choose(self.waiting(11, "standing"), "all")
        revoke_permission(company_id=self.item.company_id, grant_id=self.grant.pk)
        self.assertEqual(self.transfer(11, chosen.refetch_id), "waiting")
        self.process.assert_not_awaited()
        decide(self.item, "once")
        self.assertEqual(self.transfer(11, chosen.refetch_id), "complete")
        scope = self.process.await_args.args[1]
        self.assertEqual(list(scope.pages()), list(range(1, 12)))
        self.assertFalse(scope.ocr_if_needed)

    def test_eleven_discard_is_terminal(self):
        review = self.waiting(11)
        discarded = self.choose(review, "discard")
        self.assertIsNone(discarded.refetch_id)
        self.assertIsNotNone(discarded.decided_at)
        with self.assertRaises(ValidationError):
            self.choose(review, "all")
        self.assertEqual(self.contacts, 1)
        self.assertEqual(DownloadAttempt.objects.count(), 1)
        self.process.assert_not_awaited()

    def test_changed_bytes_cannot_reuse_selection(self):
        review = self.choose(self.waiting(10, "standing"), "select", "2,4")
        with self.assertRaisesMessage(ValidationError, "differs from the counted version"):
            self.transfer(10, review.refetch_id, size=49)
        review.refetch.refresh_from_db()
        self.assertEqual(review.refetch.state, "failed")
        self.process.assert_not_awaited()

    def test_private_form_estimate_validation_scope_and_replay(self):
        review = self.waiting(10)
        args = [self.item.company_id, self.item.pk, review.pk]
        url = reverse("companies:pages", args=args)
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.owner)
        self.assertRedirects(self.client.get(reverse("companies:permission", args=args[:2])), url)
        response = self.client.get(url)
        self.assertContains(response, "local OCR on 0 to 10 pages")
        self.assertContains(response, "25,000 estimated tokens")
        self.assertContains(response, "native text is tried first")
        self.assertEqual(self.client.post(url, {"action": "all"}).status_code, 403)
        token = self.client.cookies["csrftoken"].value

        def submit(selection, path=url):
            return self.client.post(path, {"csrfmiddlewaretoken": token, "action": "select",
                                           "selection": selection, "ocr_if_needed": "on"})

        for invalid in ("", "0", "11", "2-1", "1-12", "-2", "2.5", "2,,4"):
            with self.subTest(invalid=invalid):
                self.assertEqual(submit(invalid).status_code, 400)
        for company, item in ((self.other.company_id, self.item.pk), (self.other.company_id, self.other.pk)):
            foreign = reverse("companies:pages", args=[company, item, review.pk])
            self.assertEqual(submit("2", foreign).status_code, 404)
        review.refresh_from_db()
        self.assertEqual(review.action, "pending")
        self.assertIsNone(review.refetch_id)
        self.assertRedirects(submit("2-4,4-5,8"), url)
        self.assertRedirects(submit("2-5,8"), url)
        self.assertEqual(submit("1").status_code, 400)
        self.assertContains(self.client.get(url), "2–5, 8")
        self.assertEqual(DownloadAttempt.objects.count(), 2)

    def test_failed_decision_does_not_leave_a_refetch(self):
        review = self.waiting(10)
        with patch.object(PageDecision, "save", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.choose(review, "all")
        review.refresh_from_db()
        self.assertEqual((review.action, review.refetch_id), ("pending", None))
        self.assertEqual(DownloadAttempt.objects.count(), 1)


class ConcurrentPageDecisionTests(TransactionTestCase):
    def test_competing_decisions_create_only_one_refetch(self):
        item = request_for(inventory_sample("Fictional Guides", [GUIDE]))
        attempt = item.downloads.create(checkpoint=b"", state="complete")
        review = PageDecision.objects.create(attempt=attempt, sha256="0" * 64, page_count=10)
        barrier = Barrier(2)

        def choose(action, selection):
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    pid = cursor.fetchone()[0]
                barrier.wait(timeout=10)
                try:
                    decide_pages(company_id=item.company_id, request_id=item.pk, decision_id=review.pk,
                                 action=action, selection=selection)
                except ValidationError:
                    return pid, None
                return pid, action
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(choose, "all", ""), pool.submit(choose, "select", "2,4")]
            results = [future.result(timeout=20) for future in futures]
        review.refresh_from_db()
        self.assertNotEqual(results[0][0], results[1][0])
        self.assertCountEqual([action for _, action in results], [None, review.action])
        self.assertIsNotNone(review.refetch_id)
        self.assertEqual(item.downloads.count(), 2)
