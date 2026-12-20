import asyncio
from contextlib import asynccontextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from unittest.mock import AsyncMock, patch

import httpx
from asgiref.sync import async_to_sync
from django.test import TestCase
from django.utils import timezone

from .downloads import State, create_attempt, run_attempt, transfer_record
from .models import ServerReview
from .test_permissions import request_for
from .test_requests import inventory_sample
from .transport import DownloadError


class Body:
    status_code = 200
    peer_ip = "192.0.2.1"
    chunk = b"x" * 999_983

    def __init__(self, total, announced):
        self.headers = httpx.Headers({} if announced is None else {"Content-Length": str(announced)})
        self.total = total
        self.reads = 0

    async def aiter_bytes(self):
        remaining = self.total
        while remaining:
            piece = self.chunk[:remaining]
            self.reads += 1
            yield piece
            remaining -= len(piece)


class DownloadLimitTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        sample = inventory_sample("Fictional", ["https://documents.example/file"])
        ServerReview.objects.create(
            company=sample[0], hostname="documents.example", classification="confirmed_own",
            evidence="Fictional review.", reviewed_at=timezone.now(),
        )
        cls.request = request_for(sample, 0)

    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.files = []
        self.max_written = 0
        self.contacts = 0
        self.consume = AsyncMock(side_effect=self.check_complete)

    def temporary(self, mode):
        file = NamedTemporaryFile(mode, dir=self.directory.name)
        self.files.append(file)
        write = file.write

        def measure(data):
            written = write(data)
            self.max_written = max(self.max_written, file.tell())
            return written

        file.write = measure
        return file

    async def check_complete(self, response):
        digest = sha256()
        total = 0
        async for part in response.aiter_bytes():
            self.assertEqual(part, b"x" * len(part))
            total += len(part)
            digest.update(part)
        self.assertEqual(total, self.body.total)
        self.assertEqual(response.sha256, digest.hexdigest())
        self.digest = response.sha256

    def run_body(self, total, announced=None, exception=False, iterator=None):
        self.attempt = create_attempt(company_id=self.request.company_id, request_id=self.request.pk)
        self.body = Body(total, announced)
        if iterator:
            self.body.aiter_bytes = iterator

        @asynccontextmanager
        async def open_response(url, *, authorize_contact, deadline):
            self.assertTrue(await authorize_contact(url))
            self.contacts += 1
            yield self.body

        with patch("content.downloads.open_download", open_response), patch(
            "content.temporary.TemporaryFile", self.temporary
        ):
            try:
                return async_to_sync(run_attempt)(
                    company_id=self.request.company_id, attempt_id=self.attempt.pk,
                    consume=self.consume, size_exception_for_attempt=self.attempt.pk if exception else None,
                )
            finally:
                self.attempt.refresh_from_db()
                self.record = transfer_record(self.attempt)
                self.assertEqual(list(Path(self.directory.name).iterdir()), [])
                self.assertTrue(all(file.closed for file in self.files))

    def assert_complete(self, size, announced=None, exception=False):
        self.assertEqual(self.run_body(size, announced, exception), State.COMPLETE)
        self.consume.assert_awaited_once()
        self.assertEqual(self.record["announced_bytes"], announced)
        self.assertEqual(self.record["received_bytes"], size)
        self.assertEqual(self.record["written_bytes"], size)
        self.assertEqual(self.max_written, size)
        self.assertEqual(self.record["sha256"], self.digest)
        self.assertEqual(self.record["cause"], "complete")

    def assert_stopped(self, cause, received, written):
        self.assertEqual(self.record["cause"], cause)
        self.assertEqual(self.record["received_bytes"], received)
        self.assertEqual(self.record["written_bytes"], written)
        self.assertEqual(self.max_written, written)
        self.assertIsNone(self.record["sha256"])
        self.consume.assert_not_awaited()

    def test_exact_ordinary_limit(self):
        self.assert_complete(100_000_000, 100_000_000)

    def test_announced_ordinary_excess_never_reads_or_opens_file(self):
        self.assertEqual(self.run_body(100_000_001, 100_000_001), State.WAITING)
        self.assertEqual(self.body.reads, 0)
        self.assertEqual(self.files, [])
        self.assertEqual(self.record["announced_bytes"], 100_000_001)
        self.assert_stopped("size_decision_required", 0, 0)
        with self.assertRaises(DownloadError):
            async_to_sync(run_attempt)(
                company_id=self.request.company_id, attempt_id=self.attempt.pk, consume=self.consume
            )

    def test_indexed_excess_precedes_contact(self):
        observation = self.request.provenance.observation
        observation.size_bytes = 100_000_001
        observation.save(update_fields=["size_bytes"])
        self.assertEqual(self.run_body(1), State.WAITING)
        self.assertEqual(self.record["indexed_bytes"], observation.size_bytes)
        self.assertEqual(self.contacts, 0)
        self.assert_stopped("size_decision_required", 0, 0)

    def test_unannounced_80_mb(self):
        self.assert_complete(80_000_000)

    def test_unannounced_excess_within_chunk(self):
        self.assertEqual(self.run_body(100_000_001), State.WAITING)
        self.assert_stopped("size_decision_required", 100_000_001, 100_000_000)

    def test_exception_at_absolute_limit(self):
        self.assert_complete(200_000_000, exception=True)

    def test_exception_stream_exceeds_absolute_limit(self):
        self.assertEqual(self.run_body(200_000_001, exception=True), State.FAILED)
        self.assert_stopped("absolute_limit", 200_000_001, 200_000_000)

    def test_exception_known_absolute_excess(self):
        self.assertEqual(self.run_body(1, 200_000_001, exception=True), State.FAILED)
        self.assertEqual(self.body.reads, 0)
        self.assert_stopped("absolute_limit", 0, 0)

    def test_cancellation_removes_existing_partial(self):
        async def cancel():
            yield b"partial"
            self.assertTrue(Path(self.files[0].name).is_file())
            raise asyncio.CancelledError

        with self.assertRaises(asyncio.CancelledError):
            self.run_body(7, iterator=cancel)
        self.assertEqual(self.attempt.state, State.FAILED)
        self.assert_stopped("cancelled", 7, 7)
