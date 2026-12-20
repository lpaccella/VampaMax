import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, contextmanager
from datetime import timedelta
import fcntl
from functools import partial
from hashlib import sha256
from io import StringIO
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile
from time import monotonic, sleep
from unittest.mock import patch
from uuid import UUID, uuid4

from asgiref.sync import async_to_sync
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection, connections
from django.test import Client, TransactionTestCase
from django.urls import reverse
from django.utils import timezone
import httpx
from procrastinate.contrib.django import app
from procrastinate.contrib.django.models import ProcrastinateEvent, ProcrastinateJob
from procrastinate.exceptions import JobAborted
from procrastinate.jobs import Status

from . import processing, services
from .downloads import transfer_record
from .models import ContentRequest, DownloadAttempt, DownloadHop, PageDecision, PermissionEvent
from .tasks import deliver_content, recover_deliveries
from .test_requests import inventory_sample


URL = "https://github.com/fictional-juniper/records/blob/main/guide.pdf"
BODY = b"A19_FICTIONAL_ORIGINAL"
RASTER = b"A19_FICTIONAL_RASTER"
TEXT = b"A19_FICTIONAL_TEXT"
PROTOCOL = Path(__file__).resolve().parents[1] / "processor" / "protocol.py"

LAUNCH = """
from pathlib import Path
import runpy
import sys

source, endpoint = sys.argv[1:]
main = runpy.run_path(source)["main"]
main.__globals__["ENDPOINT"] = Path(endpoint)
sys.argv = [source]
main()
"""

DOCUMENTS = """
from types import SimpleNamespace

def inspect_document(path):
    if path.read_bytes().endswith(b"waiting"):
        return SimpleNamespace(format="pdf", page_count=10, cause="ready")
    return SimpleNamespace(format="pdf", page_count=1, cause="ready")
"""

OCR = """
import errno
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from types import SimpleNamespace

def read_document(path, *, pages, ocr_if_needed, deadline):
    deadline = min(deadline, monotonic() + 18)
    with TemporaryDirectory(prefix="ocr-") as work:
        work = Path(work)
        # A separate tool stays alive during cancellation, just like local OCR.
        with subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(120)"]) as tool:
            (work / "raster.pgm").write_bytes(b"A19_FICTIONAL_RASTER")
            (work / "text.txt").write_bytes(b"A19_FICTIONAL_TEXT")
            ready = work / "tool.pid"
            ready.write_text(str(tool.pid))
            ready.rename(work / "ready")
            while not (path.parent / "release").exists():
                if monotonic() >= deadline:
                    raise TimeoutError
                sleep(0.02)
            tool.terminate()
            tool.wait()
            if path.read_bytes().endswith(b"failure"):
                raise OSError(errno.ENOSPC, "A19_FICTIONAL_TEXT")
        page = SimpleNamespace(number=1, cause="read", method="ocr", quality="normal")
        return SimpleNamespace(
            pages_read=1, partial=False, characters=18, estimated_tokens=5,
            limits=[], interruption=None, pages=[page],
        )
"""

INTERRUPTED_WORKER = """
import os
import sys
from functools import partial
from unittest.mock import patch
import django

os.environ["DJANGO_SETTINGS_MODULE"] = "vampamax.settings"
django.setup()
from content import processing
from content.tasks import deliver_content
from content.test_cleanup import BODY, CleanupTests

attempt, *sockets = sys.argv[1:]
with patch.object(processing, "SOCKETS", tuple(sockets)):
    with patch("content.downloads.open_download", partial(CleanupTests.local_response, BODY)):
        deliver_content(attempt_id=int(attempt))
"""


class CleanupTests(TransactionTestCase):
    def setUp(self):
        self.company, self.resource, (self.provenance,) = inventory_sample("Fictional Juniper", [URL])
        self.client.force_login(get_user_model().objects.create_user("test-owner"))
        self.jobs = ProcrastinateJob.objects.filter(task_name=deliver_content.name)
        self.addCleanup(self.jobs.delete)
        self.log = StringIO()
        handler = logging.StreamHandler(self.log)
        logging.getLogger().addHandler(handler)
        self.addCleanup(logging.getLogger().removeHandler, handler)

    def request(self, *, grant=True):
        item = services.request_content(
            company=self.company, resource=self.resource, provenance=self.provenance, reason="Review the guide.",
        )
        if grant:
            services.decide_content_permission(
                company_id=self.company.pk, request_id=item.pk, action="once", decision_id=uuid4(),
            )
        return item, item.downloads.get()

    def cancel_url(self, item, attempt):
        return reverse("companies:attempt_cancel", args=[self.company.pk, item.pk, attempt.pk])

    def claim(self, attempt):
        manager = app.job_manager
        worker = async_to_sync(manager.register_worker)()
        self.addCleanup(async_to_sync(manager.unregister_worker), worker)
        job = async_to_sync(manager.fetch_job)(queues=["content"], worker_id=worker)
        self.assertIsNotNone(job)
        self.assertEqual(self.jobs.get(pk=job.id).args, {"attempt_id": attempt.pk})
        return job, worker

    def deliver(self, job):
        try:
            status = Status.SUCCEEDED
            try:
                deliver_content(**self.jobs.get(pk=job.id).args)
            except JobAborted:
                status = Status.ABORTED
            async_to_sync(app.job_manager.finish_job)(job, status, delete_job=False)
            return status
        finally:
            connections.close_all()

    def wait_for(self, probe, *futures):
        deadline = monotonic() + 12
        while monotonic() < deadline:
            value = probe()
            if value:
                return value
            for future in futures:
                if future.done():
                    self.fail(f"Delivery ended before the expected artifact: {future.result()}")
            sleep(0.03)
        self.fail("Timed out waiting for the expected artifact")

    def assert_clean_history(self, attempt, cause, *, state, digest=None):
        attempt.refresh_from_db()
        self.assertEqual(attempt.state, state)
        record = transfer_record(attempt)
        self.assertEqual(record["workflow"]["cause"], cause)
        self.assertEqual(record.get("sha256"), digest)
        if cause != "complete":
            self.assertIsNone(record["workflow"]["coverage"])
        self.assertEqual(attempt.request.provenance.url, URL)
        self.assertIsNotNone(attempt.created_at)
        prefix = UUID(int=attempt.pk).hex
        self.assertEqual(list(Path("/tmp").glob(f"{prefix}-*")), [])
        for socket in processing.SOCKETS:
            self.assertFalse(Path(socket).with_name(f"{prefix}.active").exists())
        self.assertTrue(all(job.args == {"attempt_id": job.args["attempt_id"]} for job in self.jobs))
        with connection.cursor() as cursor:
            models = (ContentRequest, DownloadAttempt, DownloadHop, PageDecision,
                      PermissionEvent, ProcrastinateJob, ProcrastinateEvent)
            for model in models:
                table = connection.ops.quote_name(model._meta.db_table)
                cursor.execute(f"SELECT row_to_json(row)::text FROM {table} AS row")
                for (value,) in cursor.fetchall():
                    for marker in (BODY, RASTER, TEXT):
                        self.assertNotIn(marker.decode(), value)
                        self.assertNotIn(marker.hex(), value)
        for marker in (BODY, RASTER, TEXT):
            self.assertNotIn(marker.decode(), self.log.getvalue())

    @contextmanager
    def processors(self, count):
        with TemporaryDirectory(prefix="a19-", dir="/tmp") as directory:
            root = Path(directory)
            protocol = root / "protocol.py"
            shutil.copyfile(PROTOCOL, protocol)
            modules = root / "processor"
            modules.mkdir()
            (modules / "documents.py").write_text(DOCUMENTS)
            (modules / "ocr.py").write_text(OCR)
            sockets = tuple(str(root / f"processor-{index}.sock") for index in range(count))
            receivers = []
            with TemporaryFile() as logs:
                try:
                    for socket in sockets:
                        # Give each receiver a separate handoff mount, as in Compose.
                        mount = Path(socket).with_suffix("")
                        mount.mkdir()
                        endpoint = str(mount / "receive.sock")
                        receivers.append((endpoint, subprocess.Popen(
                            [sys.executable, "-I", "-c", LAUNCH, str(protocol), endpoint],
                            stdout=logs, stderr=logs,
                        )))
                    self.wait_for(lambda: all(Path(endpoint).is_socket() for endpoint, _ in receivers))
                    with patch.object(processing, "SOCKETS", tuple(endpoint for endpoint, _ in receivers)):
                        yield
                        for _, receiver in receivers:
                            self.assertEqual(receiver.wait(timeout=8), 0)
                    logs.seek(0)
                    output = logs.read()
                    for marker in (BODY, RASTER, TEXT):
                        self.assertNotIn(marker, output)
                finally:
                    for _, receiver in receivers:
                        if receiver.poll() is None:
                            receiver.kill()
                            receiver.wait()

    @staticmethod
    @asynccontextmanager
    async def local_response(data, url, *, authorize_contact, deadline):
        assert url == URL and await authorize_contact(url)

        class Response:
            status_code = 200
            peer_ip = "192.0.2.10"
            headers = httpx.Headers()

            async def aiter_bytes(self):
                yield data

        yield Response()

    def artifacts(self, attempt):
        paths = list(Path("/tmp").glob(f"{UUID(int=attempt.pk).hex}-*/ocr-*/ready"))
        if not paths:
            return None
        ready, = paths
        work = ready.parent.parent
        self.assertTrue((work / "input").read_bytes().startswith(BODY))
        self.assertEqual((ready.parent / "raster.pgm").read_bytes(), RASTER)
        self.assertEqual((ready.parent / "text.txt").read_bytes(), TEXT)
        return work, int(ready.read_text())

    def test_owner_cancels_stream_after_bytes_are_present_and_stream_closes(self):
        item, attempt = self.request()
        job, _ = self.claim(attempt)
        captured = []
        closed = []
        iterator_closed_before_file = []

        @contextmanager
        def observe_file(mode):
            with TemporaryFile(mode, buffering=0) as file:
                captured.append(file)
                yield file

        @asynccontextmanager
        async def hold_stream(url, *, authorize_contact, deadline):
            self.assertTrue(await authorize_contact(url))

            class Response:
                status_code = 200
                headers = httpx.Headers()

                async def aiter_bytes(self):
                    try:
                        yield BODY
                        await asyncio.wait_for(asyncio.Event().wait(), timeout=18)
                    finally:
                        iterator_closed_before_file.append(not captured[0].closed)

            try:
                yield Response()
            finally:
                closed.append(True)

        with (patch("content.downloads.open_download", hold_stream),
              patch("content.temporary.TemporaryFile", observe_file),
              ThreadPoolExecutor(max_workers=1) as pool):
            future = pool.submit(self.deliver, job)
            self.wait_for(lambda: captured and os.pread(captured[0].fileno(), len(BODY), 0) == BODY, future)
            self.assertContains(self.client.get(reverse("companies:permission", args=[self.company.pk, item.pk])),
                                f"Cancel attempt #{attempt.pk}")
            self.assertEqual(self.client.post(self.cancel_url(item, attempt)).status_code, 302)
            self.assertEqual(future.result(timeout=12), Status.ABORTED)
        self.assertEqual(closed, [True])
        self.assertEqual(iterator_closed_before_file, [True])
        self.assertTrue(captured[0].closed)
        self.assertEqual(self.jobs.get(pk=job.id).status, "aborted")
        self.assert_clean_history(attempt, "cancelled", state="failed")
        self.assertContains(self.client.get(reverse("companies:permission", args=[self.company.pk, item.pk])),
                            f"Attempt #{attempt.pk} was cancelled.")

    def test_owner_cancels_extraction_and_reaps_tool_without_touching_other_attempt(self):
        item, first = self.request()
        _, other = self.request()
        first_job, _ = self.claim(first)
        other_job, _ = self.claim(other)
        data = BODY + b"success"

        with (self.processors(2),
              patch("content.downloads.open_download", partial(self.local_response, data)),
              ThreadPoolExecutor(max_workers=2) as pool):
            first_future = pool.submit(self.deliver, first_job)
            first_work, first_tool = self.wait_for(lambda: self.artifacts(first), first_future)
            other_future = pool.submit(self.deliver, other_job)
            other_work, other_tool = self.wait_for(lambda: self.artifacts(other), other_future)
            try:
                self.assertEqual(self.client.post(self.cancel_url(item, first)).status_code, 302)
                self.assertEqual(first_future.result(timeout=12), Status.ABORTED)
                self.assertFalse(first_work.exists())
                with self.assertRaises(ProcessLookupError):
                    os.kill(first_tool, 0)
                self.assertEqual(self.artifacts(other), (other_work, other_tool))
                os.kill(other_tool, 0)
            finally:
                (other_work / "release").touch()
            self.assertEqual(other_future.result(timeout=12), Status.SUCCEEDED)
        digest = sha256(data).hexdigest()
        self.assert_clean_history(first, "cancelled", state="failed", digest=digest)
        self.assert_clean_history(other, "complete", state="complete", digest=digest)
        self.assertEqual(transfer_record(other)["workflow"]["coverage"]["pages_read"], 1)

    def test_failure_after_raster_and_text_are_generated_is_clean(self):
        _, attempt = self.request()
        job, _ = self.claim(attempt)
        data = BODY + b"failure"

        with (self.processors(1),
              patch("content.downloads.open_download", partial(self.local_response, data)),
              ThreadPoolExecutor(max_workers=1) as pool):
            future = pool.submit(self.deliver, job)
            work, tool = self.wait_for(lambda: self.artifacts(attempt), future)
            (work / "release").touch()
            self.assertEqual(future.result(timeout=12), Status.SUCCEEDED)
            with self.assertRaises(ProcessLookupError):
                os.kill(tool, 0)
        self.assert_clean_history(attempt, "space_limit", state="failed", digest=sha256(data).hexdigest())

    def test_page_wait_and_discard_leave_no_document_and_keep_count(self):
        item, attempt = self.request()
        job, _ = self.claim(attempt)
        data = BODY + b"waiting"

        with self.processors(1), patch("content.downloads.open_download", partial(self.local_response, data)):
            self.assertEqual(self.deliver(job), Status.SUCCEEDED)
        digest = sha256(data).hexdigest()
        self.assert_clean_history(attempt, "awaiting_pages", state="complete", digest=digest)
        decision = PageDecision.objects.get(attempt=attempt)
        self.assertEqual((decision.action, decision.page_count, decision.sha256), ("pending", 10, digest))
        url = reverse("companies:pages", args=[self.company.pk, item.pk, decision.pk])
        self.assertEqual(self.client.post(url, {"action": "discard"}).status_code, 302)
        decision.refresh_from_db()
        self.assertEqual(decision.action, "discard")
        self.assertIsNone(decision.refetch_id)
        self.assertEqual(self.jobs.count(), 1)
        self.assert_clean_history(attempt, "awaiting_pages", state="complete", digest=digest)

    def test_permission_rejection_cleans_checkpoint_and_prevents_contact(self):
        item, attempt = self.request(grant=False)
        job, _ = self.claim(attempt)
        with patch("content.downloads.open_download") as download:
            self.assertEqual(self.deliver(job), Status.SUCCEEDED)
            attempt.refresh_from_db()
            self.assertEqual(attempt.state, "waiting")
            services.decide_content_permission(
                company_id=self.company.pk, request_id=item.pk, action="reject", decision_id=uuid4(),
            )
            deliver_content(attempt_id=attempt.pk)
            download.assert_not_called()
        self.assert_clean_history(attempt, "rejected", state="rejected")

    def test_cancellation_requires_authenticated_csrf_post_for_exact_request(self):
        item, attempt = self.request()
        unrelated, other = self.request()
        url = self.cancel_url(item, attempt)
        self.assertEqual(Client().post(url).status_code, 302)
        self.assertEqual(self.client.get(url).status_code, 405)
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(get_user_model().objects.get(username="test-owner"))
        self.assertEqual(protected.post(url).status_code, 403)
        self.assertEqual(self.client.post(self.cancel_url(unrelated, attempt)).status_code, 404)
        self.assertEqual(self.client.post(self.cancel_url(item, other)).status_code, 404)
        for _ in range(2):
            self.assertEqual(self.client.post(url).status_code, 302)
        self.assertEqual(self.jobs.get(args={"attempt_id": attempt.pk}).status, "cancelled")
        self.assertEqual(self.jobs.get(args={"attempt_id": other.pk}).status, "todo")
        self.assert_clean_history(attempt, "cancelled", state="failed")

    def test_recovery_keeps_cancellation_for_a_stalled_worker(self):
        item, attempt = self.request()
        job, worker = self.claim(attempt)
        attempt.state = DownloadAttempt.State.RUNNING
        attempt.save(update_fields=["state"])
        self.assertEqual(self.client.post(self.cancel_url(item, attempt)).status_code, 302)
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE procrastinate_workers SET last_heartbeat = %s WHERE id = %s",
                [timezone.now() - timedelta(seconds=settings.WORKER_STALLED_SECONDS + 5), worker],
            )
        with TemporaryDirectory(prefix="a19-") as directory:
            socket = Path(directory) / "receive.sock"
            lease = socket.with_name(f"{UUID(int=attempt.pk).hex}.active")
            with patch.object(processing, "SOCKETS", (str(socket),)):
                with lease.open("xb") as active:
                    fcntl.flock(active, fcntl.LOCK_EX)
                    async_to_sync(recover_deliveries.func)(timestamp=0)
                    self.assertEqual(self.jobs.get(pk=job.id).status, "doing")
                for _ in range(2):
                    async_to_sync(recover_deliveries.func)(timestamp=0)
        self.assertEqual(self.jobs.get(pk=job.id).status, "aborted")
        self.assertEqual(item.downloads.count(), 1)
        self.assert_clean_history(attempt, "cancelled", state="failed")

    def test_worker_disconnect_cleans_extraction_before_recovery_rechecks_permission(self):
        item, attempt = self.request()
        job, worker = self.claim(attempt)
        with self.processors(1), TemporaryFile() as logs:
            with subprocess.Popen(
                [sys.executable, "-c", INTERRUPTED_WORKER, str(attempt.pk), *processing.SOCKETS],
                env={**os.environ, "POSTGRES_DB": connection.settings_dict["NAME"]},
                stdout=logs, stderr=logs,
            ) as delivery:
                try:
                    work, tool = self.wait_for(lambda: self.artifacts(attempt))
                    self.assertIsNone(delivery.poll())
                    delivery.kill()
                    self.assertLess(delivery.wait(timeout=8), 0)
                    self.wait_for(lambda: not work.exists())
                    with self.assertRaises(ProcessLookupError):
                        os.kill(tool, 0)
                finally:
                    if delivery.poll() is None:
                        delivery.kill()
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE procrastinate_workers SET last_heartbeat = %s WHERE id = %s",
                [timezone.now() - timedelta(seconds=settings.WORKER_STALLED_SECONDS + 5), worker],
            )
        async_to_sync(recover_deliveries.func)(timestamp=0)
        self.assertEqual(self.jobs.get(pk=job.id).status, "todo")
        with patch("content.downloads.open_download") as download:
            self.deliver(self.claim(attempt)[0])
            retry = item.downloads.latest("pk")
            self.assertNotEqual(retry.pk, attempt.pk)
            self.deliver(self.claim(retry)[0])
            download.assert_not_called()
        retry.refresh_from_db()
        self.assertEqual(retry.state, "waiting")
        self.assertEqual(item.permission_events.filter(action=PermissionEvent.Action.USE).count(), 1)
        self.assert_clean_history(attempt, "interrupted", state="failed")
