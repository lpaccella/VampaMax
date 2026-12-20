from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import timedelta
from hashlib import sha256
import os
from pathlib import Path
from threading import Barrier, Event
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from asgiref.sync import async_to_sync
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection, connections
from django.test import TransactionTestCase
from django.urls import reverse
from django.utils import timezone
import httpx
import psycopg
from procrastinate.contrib.django import app
from procrastinate.contrib.django.models import ProcrastinateJob
from procrastinate.jobs import Status

from . import services
from .downloads import transfer_record
from .models import ContentRequest, DownloadAttempt, PageDecision, PermissionEvent
from .permissions import authorize_access, revoke_permission
from .processing import DocumentInfo
from .tasks import deliver_content, recover_deliveries
from .test_requests import inventory_sample


GUIDE = "https://github.com/fictional-orchid/records/blob/main/guide.pdf"
FIXTURES = Path(__file__).resolve().parent.parent / "processor" / "tests" / "fixtures"


class LocalBody:
    status_code = 200
    peer_ip = "192.0.2.10"

    def __init__(self, data):
        self.data = data
        self.headers = httpx.Headers({"Content-Length": str(len(data))})

    async def aiter_bytes(self):
        yield self.data


class WorkflowTests(TransactionTestCase):
    def setUp(self):
        self.company, self.resource, provenances = inventory_sample("Fictional Orchid", [GUIDE])
        self.provenance = provenances[0]
        self.addCleanup(self.jobs().delete)
        self.contacts = []
        self.scopes = []
        self.data = b"fictional bytes"
        self.page_count = 10

    def jobs(self):
        return ProcrastinateJob.objects.filter(task_name=deliver_content.name)

    def request(self):
        return services.request_content(
            company=self.company, resource=self.resource, provenance=self.provenance, reason="Review the guide.",
        )

    def grant(self, item, *, action="once", decision_id=None):
        return services.decide_content_permission(
            company_id=self.company.pk, request_id=item.pk, action=action, decision_id=decision_id or uuid4(),
        )

    def choose(self, review):
        return services.decide_content_pages(
            company_id=self.company.pk, request_id=review.attempt.request_id, decision_id=review.pk,
            action="select", selection="2,4", ocr_if_needed=True,
        )

    @asynccontextmanager
    async def local_response(self, url, *, authorize_contact, deadline):
        self.assertEqual(url, GUIDE)
        self.assertTrue(await authorize_contact(url))
        self.contacts.append(url)
        yield LocalBody(self.data)

    @asynccontextmanager
    async def fake_processor(self, response, *, attempt_id):
        self.assertEqual(response.sha256, sha256(self.data).hexdigest())
        self.assertGreater(attempt_id, 0)
        yield self

    @property
    def info(self):
        return DocumentInfo("pdf", self.page_count, "ready")

    async def read_pages(self, scope):
        self.scopes.append((list(scope.pages()), scope.ocr_if_needed))
        return {"cause": "complete", "pages_read": len(self.scopes[-1][0])}

    def claim(self):
        manager = app.job_manager
        worker_id = async_to_sync(manager.register_worker)()
        self.addCleanup(async_to_sync(manager.unregister_worker), worker_id)
        job = async_to_sync(manager.fetch_job)(queues=["content"], worker_id=worker_id)
        self.assertIsNotNone(job)
        self.assertEqual(job.task_name, deliver_content.name)
        return job, worker_id

    def expire_worker(self, worker_id):
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE procrastinate_workers SET last_heartbeat = %s WHERE id = %s",
                [timezone.now() - timedelta(seconds=settings.WORKER_STALLED_SECONDS + 5), worker_id],
            )

    def run_queued(self, attempt_id):
        job, _ = self.claim()
        args = self.jobs().get(pk=job.id).args
        self.assertEqual(args, {"attempt_id": attempt_id})
        deliver_content(**args)
        async_to_sync(app.job_manager.finish_job)(job, Status.SUCCEEDED, delete_job=False)

    def test_request_and_queue_rollback_on_independent_postgresql_connection(self):
        original = services._enqueue
        observer = psycopg.connect(**connection.get_connection_params(), autocommit=True)
        self.addCleanup(observer.close)

        def observed_counts():
            with observer.cursor() as cursor:
                cursor.execute(
                    "SELECT (SELECT count(*) FROM content_contentrequest), "
                    "(SELECT count(*) FROM content_downloadattempt), "
                    "(SELECT count(*) FROM procrastinate_jobs WHERE task_name = %s)",
                    [deliver_content.name],
                )
                return cursor.fetchone()

        def fail_after_defer(attempt_id):
            original(attempt_id)
            self.assertEqual((ContentRequest.objects.count(), DownloadAttempt.objects.count(), self.jobs().count()),
                             (1, 1, 1))
            self.assertEqual(observed_counts(), (0, 0, 0))
            raise RuntimeError("Rollback after deferral")

        with patch.object(services, "_enqueue", side_effect=fail_after_defer), self.assertRaises(RuntimeError):
            self.request()
        self.assertEqual(observed_counts(), (0, 0, 0))
        item = self.request()
        self.assertEqual(observed_counts(), (1, 1, 1))
        self.assertEqual(self.jobs().get().args, {"attempt_id": item.downloads.get().pk})

    def test_page_transition_attempt_and_deferral_roll_back_together(self):
        item = self.request()
        attempt = item.downloads.get()
        self.run_queued(attempt.pk)  # No permission is available.
        attempt.state = DownloadAttempt.State.COMPLETE
        attempt.save(update_fields=["state"])
        review = PageDecision.objects.create(attempt=attempt, sha256="0" * 64, page_count=10)

        original = services._enqueue

        def fail_after_defer(attempt_id):
            original(attempt_id)
            self.assertEqual(self.jobs().filter(status="todo").count(), 1)
            raise RuntimeError("Rollback after choosing pages")

        with patch.object(services, "_enqueue", side_effect=fail_after_defer), self.assertRaises(RuntimeError):
            self.choose(review)
        review.refresh_from_db()
        self.assertEqual((review.action, review.refetch_id), (PageDecision.Action.PENDING, None))
        self.assertEqual(item.downloads.count(), 1)
        self.assertFalse(self.jobs().filter(status="todo").exists())

    def test_two_simultaneous_deliveries_make_one_contact(self):
        self.page_count = 1
        item = self.request()
        attempt = item.downloads.get()
        grant = self.grant(item)
        self.assertEqual(self.jobs().count(), 1)
        job, _ = self.claim()
        args = self.jobs().get(pk=job.id).args
        barrier = Barrier(2)
        contacted = Event()
        releasing = Event()

        @asynccontextmanager
        async def hold_contact(url, **kwargs):
            async with self.local_response(url, **kwargs) as response:
                contacted.set()
                if not releasing.wait(timeout=10):
                    raise RuntimeError("Timed out waiting for the concurrent delivery")
                yield response

        def deliver():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    pid = cursor.fetchone()[0]
                barrier.wait(timeout=10)
                deliver_content(**args)
                return pid
            finally:
                connections.close_all()

        with (patch("content.downloads.open_download", hold_contact),
              patch("content.services.inspect_response", self.fake_processor),
              ThreadPoolExecutor(max_workers=2) as pool):
            deliveries = [pool.submit(deliver) for _ in range(2)]
            reached_contact = contacted.wait(timeout=10)
            releasing.set()
            pids = [future.result(timeout=15) for future in deliveries]
        self.assertTrue(reached_contact)
        self.assertEqual(len(set(pids)), 2)
        async_to_sync(app.job_manager.finish_job)(job, Status.SUCCEEDED, delete_job=False)
        attempt.refresh_from_db()
        self.assertEqual((len(self.contacts), grant.effects.count(), len(self.scopes)), (1, 1, 1))
        self.assertEqual(transfer_record(attempt)["workflow"]["coverage"]["pages_read"], 1)

    def test_private_post_resume_requires_a_fresh_one_time_grant(self):
        company = self.company.pk
        self.client.force_login(get_user_model().objects.create_user("test-owner"))
        create = reverse("companies:provenance_requests", args=[company, self.resource.pk, self.provenance.pk])
        self.assertEqual(self.client.post(create, {"reason": "Review the guide."}).status_code, 302)
        item = ContentRequest.objects.get()
        original = item.downloads.get()
        permission = reverse("companies:permission_decide", args=[company, item.pk])

        def allow(key):
            self.assertEqual(self.client.post(permission, {"action": "once", "decision_id": key}).status_code, 302)

        with (patch("content.downloads.open_download", self.local_response),
              patch("content.services.inspect_response", self.fake_processor)):
            self.run_queued(original.pk)
            self.assertEqual(self.contacts, [])
            key = uuid4()
            allow(key)
            self.run_queued(original.pk)
            review = PageDecision.objects.get(attempt=original)
            url = reverse("companies:pages", args=[company, item.pk, review.pk])
            choice = {"action": "select", "selection": "2,4", "ocr_if_needed": "on"}
            self.assertEqual(self.client.post(url, choice).status_code, 302)
            self.assertEqual(self.client.post(url, choice).status_code, 302)
            review.refresh_from_db()
            self.run_queued(review.refetch_id)
            allow(key)
            self.assertFalse(self.jobs().filter(status="todo").exists())
            self.assertEqual((len(self.contacts), self.scopes), (1, []))
            self.assertEqual(item.permission_events.get(decision_id=key).effects.count(), 1)
            allow(uuid4())
            self.run_queued(review.refetch_id)
            self.assertEqual((len(self.contacts), self.scopes), (2, [([2, 4], True)]))
        review.refetch.refresh_from_db()
        self.assertEqual(transfer_record(review.refetch)["workflow"]["coverage"]["pages_read"], 2)

    def test_revocation_is_checked_in_the_worker_before_contact(self):
        item = self.request()
        attempt = item.downloads.get()
        grant = self.grant(item, action="standing")
        revoke_permission(company_id=self.company.pk, grant_id=grant.pk)
        with patch("content.downloads.open_download", self.local_response):
            self.run_queued(attempt.pk)
        attempt.refresh_from_db()
        self.assertEqual((attempt.state, self.contacts), (DownloadAttempt.State.WAITING, []))

    def test_refetch_with_changed_bytes_never_reaches_processor(self):
        item = self.request()
        original = item.downloads.get()
        self.grant(item, action="standing")
        with (patch("content.downloads.open_download", self.local_response),
              patch("content.services.inspect_response", side_effect=self.fake_processor) as inspect):
            self.run_queued(original.pk)
            review = self.choose(PageDecision.objects.get(attempt=original))
            self.data += b" changed"
            self.run_queued(review.refetch_id)
        inspect.assert_called_once()
        self.assertEqual((len(self.contacts), self.scopes), (2, []))
        review.refetch.refresh_from_db()
        self.assertEqual(review.refetch.state, DownloadAttempt.State.FAILED)
        self.assertEqual(transfer_record(review.refetch)["workflow"]["cause"], "version_changed")

    def test_stalled_delivery_after_possible_contact_gets_a_new_permission_check(self):
        item = self.request()
        attempt = item.downloads.get()
        grant = self.grant(item)
        job, worker = self.claim()
        # Emulate the exact durable boundary a dead worker can leave.
        attempt.state = DownloadAttempt.State.RUNNING
        attempt.save(update_fields=["state"])
        hop = attempt.hops.create(origin=grant.origin, url_digest=grant.url_digest)
        authorize_access(company_id=self.company.pk, request_id=item.pk, hop_id=hop.pk)
        self.expire_worker(worker)
        async_to_sync(recover_deliveries.func)(timestamp=0)
        queued = self.jobs().get(pk=job.id)
        self.assertEqual((queued.status, queued.attempts), ("todo", 1))
        with patch("content.downloads.open_download", self.local_response):
            self.run_queued(attempt.pk)
            retry = item.downloads.latest("pk")
            self.assertNotEqual(retry.pk, attempt.pk)
            self.run_queued(retry.pk)
        attempt.refresh_from_db()
        retry.refresh_from_db()
        self.assertEqual((transfer_record(attempt)["workflow"]["cause"], retry.state, self.contacts),
                         ("interrupted", DownloadAttempt.State.WAITING, []))
        self.assertEqual(grant.effects.count(), 1)

    def test_stalled_delivery_yields_to_a_queued_permission_wakeup(self):
        item = self.request()
        attempt = item.downloads.get()
        job, worker = self.claim()
        self.grant(item)
        self.expire_worker(worker)
        async_to_sync(recover_deliveries.func)(timestamp=0)
        self.assertEqual(self.jobs().get(pk=job.id).status, "failed")
        self.assertEqual(self.jobs().filter(status="todo").count(), 1)
        self.page_count = 1
        with (patch("content.downloads.open_download", self.local_response),
              patch("content.services.inspect_response", self.fake_processor)):
            self.run_queued(attempt.pk)
        self.assertEqual(len(self.contacts), 1)

    @skipUnless(os.environ.get("VAMPAMAX_TEST_PROCESSOR") == "1", "requires isolated processor sockets")
    def test_queued_download_reaches_real_processor_and_persists_only_coverage(self):
        self.data = (FIXTURES / "mixed.pdf").read_bytes()
        item = self.request()
        attempt = item.downloads.get()
        grant = self.grant(item)
        with patch("content.downloads.open_download", self.local_response):
            # Use the same pooled connector and worker entry point as the CLI.
            with app.replace_connector(app.connector.get_worker_connector()):
                with app.open():
                    app.run_worker(queues=["content"], wait=False)
        attempt.refresh_from_db()
        record = transfer_record(attempt)
        self.assertEqual(record["sha256"], sha256(self.data).hexdigest())
        self.assertEqual(record["workflow"]["cause"], "complete")
        coverage = record["workflow"]["coverage"]
        self.assertEqual((coverage["pages_read"], coverage["page_count"], coverage["partial"]), (2, 3, True))
        self.assertEqual([(page["number"], page["method"], page["cause"]) for page in coverage["pages"]],
                         [(1, "native", "read"), (2, "ocr", "read"), (3, "ocr", "illegible")])
        self.assertNotIn(b"Fictional Orchid", bytes(attempt.checkpoint))
        self.assertNotIn(b"Native Juniper", bytes(attempt.checkpoint))
        job = self.jobs().get()
        self.assertEqual((job.status, job.args), ("succeeded", {"attempt_id": attempt.pk}))
        self.assertEqual(grant.effects.filter(action=PermissionEvent.Action.USE).count(), 1)
