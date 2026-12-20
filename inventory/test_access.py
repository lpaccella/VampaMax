import json
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
import psycopg
from cryptography.fernet import Fernet
from django.core.management import call_command
from django.db import connection, connections
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from procrastinate.contrib.django.models import ProcrastinateJob

from companies.credentials import encrypt_credential
from jobs.testing import clean_created_queue_rows_after_test

from companies.models import Company, CompanyQuery, CompanySourceCredential, Source

from .models import Observation, Resource, SearchRunStatus
from .runner import next_pending_query
from .services import resume_search, start_search
from .tasks import run_search_page


class MetadataAccessTests(TransactionTestCase):
    def setUp(self):
        clean_created_queue_rows_after_test(self)
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        key_file = Path(scratch.name) / "key"
        key_file.write_bytes(Fernet.generate_key())
        self.enterContext(override_settings(CREDENTIALS_MASTER_KEY_FILE=str(key_file)))

        self.company = Company.objects.create(name="Estela Nácar")
        self.source = self.company.sources.create(source=Source.GRAYHATWARFARE, enabled=True)
        self.query = self.source.queries.create(
            kind=CompanyQuery.Kind.LITERAL, original_text="Fixture.txt", enabled=True
        )
        self.token = token_urlsafe(32)
        ciphertext = encrypt_credential(self.token)
        self.credential = CompanySourceCredential.objects.create(
            company_source=self.source, ciphertext=ciphertext
        )
        self.scope = {
            "company_id": self.company.pk,
            "company_query_id": self.query.pk,
            "credential_sha256": sha256(ciphertext).hexdigest(),
            "effective_query": self.query.original_text,
            "bucket_filter": "estela-fixture.storage.example",
            "storage_type": "aws",
            "bucket": "estela-fixture",
            "path": "Guides/Fixture.txt",
            "page_limit": 1,
            "max_offset": 0,
            "max_requests": 2,
        }
        self.run = start_search(self.source.pk)
        self.first = self.queued_jobs().get()
        self.observer = psycopg.connect(**connection.get_connection_params(), autocommit=True)
        self.addCleanup(self.observer.close)
        self.addCleanup(self.delete_queue_jobs)

        self.requests = []
        self.observed_counts = []
        self.respond = self.sample_response
        http_client = httpx.Client

        def fake_client(**options):
            return http_client(**(options | {"transport": httpx.MockTransport(self.read_request)}))

        self.enterContext(patch("inventory.connectors.grayhatwarfare.httpx.Client", side_effect=fake_client))

    @staticmethod
    def delete_queue_jobs():
        with connection.cursor() as cursor:
            cursor.execute(
                "DELETE FROM procrastinate_jobs WHERE task_name = %s", [run_search_page.name]
            )

    @staticmethod
    def queued_jobs():
        return ProcrastinateJob.objects.filter(task_name=run_search_page.name).order_by("pk")

    def reading_enabled(self, **changes):
        return override_settings(
            INVENTORY_REAL_ENABLED=True, INVENTORY_APPROVED_SCOPE=json.dumps(self.scope | changes)
        )

    def read_request(self, request):
        self.requests.append(request)
        with self.observer.cursor() as cursor:
            cursor.execute("SELECT request_count FROM inventory_searchrun WHERE id = %s", [self.run.pk])
            self.observed_counts.append(cursor.fetchone()[0])
        return self.respond(request)

    def sample_response(self, request, **file_changes):
        row = {
            "filename": self.scope["effective_query"],
            "type": self.scope["storage_type"],
            "bucket": self.scope["bucket"],
            "fullPath": self.scope["path"],
            "url": "https://objects.example/fixture.txt",
        }
        return httpx.Response(200, json={"meta": {"results": 1}, "files": [row | file_changes]})

    def assert_paused(self, reason_code, *, reserved_attempts=0):
        self.run.refresh_from_db()
        self.assertEqual(self.run.status, SearchRunStatus.PAUSED)
        self.assertEqual(self.run.reason_code, reason_code)
        self.assertEqual(self.run.request_count, reserved_attempts)
        self.assertEqual(len(self.requests), reserved_attempts)
        self.assertFalse(Resource.objects.exists())

    def test_disabled_mode_blocks_an_otherwise_approved_request(self):
        with self.reading_enabled(), override_settings(INVENTORY_REAL_ENABLED=False):
            run_search_page(**self.first.args)
        self.assert_paused("access_denied")

    def test_unconfigured_and_malformed_scopes_block_reading(self):
        for raw_scope in ("", "{", "{}", json.dumps(self.scope | {"bucket_filter": "*.example"})):
            with self.subTest(scope=raw_scope):
                with override_settings(INVENTORY_REAL_ENABLED=True, INVENTORY_APPROVED_SCOPE=raw_scope):
                    run_search_page(**self.queued_jobs().last().args)
                self.assert_paused("access_denied")
                self.assertTrue(resume_search(self.run.pk))

    def test_disabling_the_configured_source_blocks_an_existing_run(self):
        self.source.enabled = False
        self.source.save(update_fields=("enabled",))
        with self.reading_enabled():
            run_search_page(**self.first.args)
        self.assert_paused("access_denied")

    def test_another_company_is_outside_the_approved_scope(self):
        other = Company.objects.create(name="Orla Junco")
        with self.reading_enabled(company_id=other.pk):
            run_search_page(**self.first.args)
        self.assert_paused("access_denied")

    def test_a_missing_credential_blocks_reading(self):
        self.credential.delete()
        with self.reading_enabled():
            run_search_page(**self.first.args)
        self.assert_paused("access_denied")

    def test_a_credential_under_another_company_source_cannot_be_used(self):
        other = Company.objects.create(name="Orla Junco")
        other_source = other.sources.create(source=Source.GRAYHATWARFARE, enabled=True)
        self.credential.company_source = other_source
        self.credential.save(update_fields=("company_source",))
        with self.reading_enabled():
            run_search_page(**self.first.args)
        self.assert_paused("access_denied")

    def test_rotating_the_credential_requires_a_matching_scope(self):
        self.credential.ciphertext = encrypt_credential(token_urlsafe(32))
        self.credential.save(update_fields=("ciphertext",))
        with self.reading_enabled():
            run_search_page(**self.first.args)
        self.assert_paused("access_denied")

    def test_missing_master_key_blocks_reading_before_transport(self):
        with self.reading_enabled(), override_settings(CREDENTIALS_MASTER_KEY_FILE=None):
            run_search_page(**self.first.args)
        self.assert_paused("access_denied")

    def test_query_outside_the_sample_is_blocked(self):
        with self.reading_enabled(effective_query="Other.txt", path="Guides/Other.txt"):
            run_search_page(**self.first.args)
        self.assert_paused("filter_restriction")

    def test_a_changed_or_disabled_query_snapshot_cannot_be_read(self):
        self.query.original_text = "Changed.txt"
        self.query.save(update_fields=("original_text",))
        with self.reading_enabled():
            run_search_page(**self.first.args)
        self.assert_paused("filter_restriction")
        self.query.original_text = self.scope["effective_query"]
        self.query.enabled = False
        self.query.save(update_fields=("original_text", "enabled"))
        self.assertTrue(resume_search(self.run.pk))
        with self.reading_enabled():
            run_search_page(**self.queued_jobs().last().args)
        self.assert_paused("filter_restriction")

    def test_an_offset_outside_the_approved_filters_sends_nothing(self):
        self.run.queries.update(position=1)
        with self.reading_enabled():
            run_search_page(**(self.first.args | {"expected_position": 1}))
        self.assert_paused("filter_restriction")

    def test_worker_reads_one_approved_metadata_page_with_the_correct_credential(self):
        with self.reading_enabled():
            call_command("procrastinate", "worker", "--one-shot", "--queues=inventory")
            run_search_page(**self.first.args)

        self.assertEqual(self.observed_counts, [1])
        request, = self.requests
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.url.host, "buckets.grayhatwarfare.com")
        self.assertEqual(request.url.path, "/api/v2/files")
        self.assertEqual(dict(request.url.params), {
            "buckets": self.scope["bucket_filter"], "keywords": self.scope["effective_query"],
            "start": "0", "limit": "1",
        })
        self.assertTrue(request.headers.get("Authorization") == f"Bearer {self.token}")
        self.assertNotIn(self.token, str(request.url))
        self.assertNotIn(self.token, json.dumps(self.first.args))
        self.assertEqual(self.queued_jobs().get().status, "succeeded")
        self.run.refresh_from_db()
        self.assertEqual((self.run.status, self.run.request_count), (SearchRunStatus.COMPLETED, 1))
        self.assertEqual(Resource.objects.get().path, self.scope["path"])
        self.assertEqual(Observation.objects.count(), 1)

    def test_an_out_of_sample_provider_result_is_discarded(self):
        self.respond = lambda request: self.sample_response(request, fullPath="Unapproved/Fixture.txt")
        with self.reading_enabled():
            run_search_page(**self.first.args)
        self.assert_paused("filter_restriction", reserved_attempts=1)

    def test_a_credential_echoed_in_provider_metadata_is_discarded(self):
        self.respond = lambda request: self.sample_response(request, url=f"https://objects.example/{self.token}")
        with self.reading_enabled():
            run_search_page(**self.first.args)
        self.run.refresh_from_db()
        self.assertEqual(self.run.status, SearchRunStatus.FAILED)
        self.assertEqual(self.run.reason_code, "invalid_response")
        self.assertNotIn(self.token, self.run.reason_detail)
        self.assertFalse(Resource.objects.exists())

    def test_timeouts_and_retries_share_one_persistent_request_limit(self):
        def time_out(request):
            raise httpx.ReadTimeout("Fixture timeout", request=request)

        self.respond = time_out
        now = timezone.now()
        with self.reading_enabled(), patch("inventory.tasks.timezone.now", return_value=now) as clock:
            run_search_page(**self.first.args)
            retry = self.queued_jobs().last()
            self.assertEqual(retry.scheduled_at, now + timedelta(seconds=30))
            run_search_page(**retry.args)
            self.assertEqual(self.observed_counts, [1])

            clock.return_value = retry.scheduled_at
            run_search_page(**self.first.args)
            run_search_page(**retry.args)
            next_retry = self.queued_jobs().last()
            self.assertEqual(next_retry.scheduled_at, retry.scheduled_at + timedelta(seconds=60))
            self.assertEqual(next_retry.scheduled_at, next_pending_query(self.run).next_retry_at)

            clock.return_value = next_retry.scheduled_at
            run_search_page(**next_retry.args)
            self.assert_paused("quota_exhausted", reserved_attempts=2)
            self.assertEqual(self.observed_counts, [1, 2])
            self.assertEqual(self.queued_jobs().count(), 3)

            self.assertTrue(resume_search(self.run.pk))
            run_search_page(**self.queued_jobs().last().args)
            self.assert_paused("quota_exhausted", reserved_attempts=2)

    def test_redelivery_after_interruptions_spends_the_remaining_budget(self):
        def interrupt(_request):
            raise RuntimeError("Fixture worker interrupted")

        self.respond = interrupt
        with self.reading_enabled():
            for attempt in (1, 2):
                with self.assertRaisesRegex(RuntimeError, "Fixture worker interrupted"):
                    run_search_page(**self.first.args)
                connections.close_all()
                self.run.refresh_from_db()
                self.assertEqual(self.run.request_count, attempt)
                self.assertEqual(self.run.status, SearchRunStatus.RUNNING)
                self.assertEqual(self.queued_jobs().count(), 1)

            run_search_page(**self.first.args)

        self.assertEqual(self.observed_counts, [1, 2])
        self.assert_paused("quota_exhausted", reserved_attempts=2)

    def test_a_failed_continuation_rolls_back_the_page_and_keeps_the_request_charge(self):
        def partial_page(request):
            payload = self.sample_response(request).json()
            payload["meta"]["results"] = 2
            return httpx.Response(200, json=payload)

        self.respond = partial_page
        with (
            self.reading_enabled(max_offset=1),
            patch("inventory.tasks._enqueue_pending_page", side_effect=RuntimeError("Fixture enqueue failed")),
        ):
            with self.assertRaisesRegex(RuntimeError, "Fixture enqueue failed"):
                run_search_page(**self.first.args)

        self.run.refresh_from_db()
        self.assertEqual(self.run.request_count, 1)
        self.assertEqual(next_pending_query(self.run).position, 0)
        self.assertFalse(Resource.objects.exists())
        self.assertEqual(self.queued_jobs().count(), 1)

        self.respond = self.sample_response
        with self.reading_enabled(max_offset=1):
            run_search_page(**self.first.args)
        self.run.refresh_from_db()
        self.assertEqual((self.run.status, self.run.request_count), (SearchRunStatus.COMPLETED, 2))
        self.assertEqual(self.observed_counts, [1, 2])
        self.assertEqual(Resource.objects.count(), 1)
