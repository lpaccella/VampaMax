import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
import psycopg
from cryptography.fernet import Fernet
from django.db import connection
from django.test import TransactionTestCase, override_settings
from procrastinate.contrib.django.models import ProcrastinateJob

from companies.credentials import encrypt_credential
from jobs.testing import clean_created_queue_rows_after_test

from companies.models import Company, CompanyQuery, CompanySourceCredential, Source

from . import tasks
from .absence import ScopedPageResult
from .connectors.contracts import (
    NormalizedReference, PageCoverage, PageReason, PageReasonCode, PageResult, StorageLocation,
)
from .models import (
    AbsenceComparison, MetadataAccount, QueryAbsence, SearchCoverage, SearchRunQuery,
)
from .persistence import persist_page
from .runner import create_search_run, run_next_page_with_retry
from .services import start_search


class AbsenceTests(TransactionTestCase):
    observed_at = datetime(2027, 2, 3, 9, tzinfo=UTC)
    captured_at = datetime(2026, 11, 12, 12, tzinfo=UTC)
    reference = NormalizedReference(
        name="Guide.txt",
        storage=StorageLocation(storage_type="aws", bucket="fixture", path="Public/Guide.txt"),
        url="https://objects.example/guide.txt",
        provider_id="00042",
    )
    other_reference = replace(
        reference, name="Index.txt", storage=replace(reference.storage, path="Public/Index.txt"),
        provider_id="00043",
    )
    missing_reference = replace(
        reference, name="Visit.txt", storage=replace(reference.storage, path="Public/Visit.txt"),
        provider_id="00044",
    )

    def setUp(self):
        clean_created_queue_rows_after_test(self)
        company = Company.objects.create(name="Bruma Nácar")
        self.source = company.sources.create(source=Source.GRAYHATWARFARE, enabled=True)
        self.configured_query = self.source.queries.create(
            kind=CompanyQuery.Kind.LITERAL, original_text="Guide.txt", enabled=True,
        )
        self.clock = self.enterContext(patch("inventory.persistence.timezone.now", return_value=self.observed_at))
        self.addCleanup(self.delete_queue_jobs)

    @staticmethod
    def delete_queue_jobs():
        with connection.cursor() as cursor:
            cursor.execute(
                "DELETE FROM procrastinate_jobs WHERE task_name = %s", [tasks.run_search_page.name]
            )

    def read(self, run, coverage, *references, scope="fixture/public", **kwargs):
        def reader(request):
            fields = {
                "request": request, "coverage": coverage, "references": references, **kwargs,
            }
            if scope is None:
                return PageResult(**fields)
            return ScopedPageResult(scope_key=scope, **fields)

        return run_next_page_with_retry(run.pk, reader)

    def establish_baseline(self, *references, scope="fixture/public"):
        run = create_search_run(self.source.pk)
        self.read(run, PageCoverage.COMPLETE, *(references or (self.reference,)), scope=scope)
        return run.queries.get()

    def test_final_empty_page_compares_all_pages_and_preserves_history(self):
        archive = self.source.company.sources.create(source=Source.WAYBACK, enabled=True)
        archive.queries.create(
            kind=CompanyQuery.Kind.LITERAL, original_text=self.reference.url, enabled=True
        )
        archive_run = create_search_run(archive.pk)
        historical_capture = replace(self.reference, captured_at=self.captured_at, provider_id="archive-007")
        self.read(archive_run, PageCoverage.COMPLETE, historical_capture, scope="archive/fixture")
        archive_observation = archive_run.queries.get().observations.get()
        baseline = self.establish_baseline(self.reference, self.missing_reference)
        missing = baseline.observations.get(name=self.missing_reference.name)
        resource = missing.resource

        self.clock.return_value += timedelta(days=1)
        current = create_search_run(self.source.pk)
        self.read(current, PageCoverage.PARTIAL, self.reference, next_position=1)
        self.read(current, PageCoverage.PARTIAL, self.other_reference, next_position=2)
        self.assertFalse(QueryAbsence.objects.exists())
        last_page = self.read(current, PageCoverage.EMPTY)
        query = current.queries.get()
        self.assertFalse(persist_page(query.pk, last_page, expected_pages_processed=2))

        absence = query.absences.get()
        self.assertEqual(query.coverage, SearchCoverage.COMPLETE)
        self.assertEqual(query.pages_processed, 3)
        self.assertEqual(query.absence_comparison, AbsenceComparison.COMPARABLE)
        self.assertEqual(query.comparison_query_id, baseline.pk)
        self.assertEqual(absence.previous_observation_id, missing.pk)
        self.assertEqual(absence.recorded_at, self.clock.return_value)
        self.assertEqual(missing.provenance.provider_id, "00044")
        resource.refresh_from_db()
        self.assertEqual(resource.first_detected_at, self.observed_at)
        self.assertEqual(resource.last_observed_at, self.observed_at)
        self.assertIsNone(resource.last_relevant_change_at)
        archive_observation.refresh_from_db()
        self.assertEqual(archive_observation.captured_at, self.captured_at)
        self.assertIsNone(archive_observation.published_at)
        self.assertEqual(archive_observation.provenance.provider_id, "archive-007")

    def test_complete_nonempty_page_can_record_an_absence(self):
        baseline = self.establish_baseline()
        current = create_search_run(self.source.pk)
        self.read(current, PageCoverage.COMPLETE, self.other_reference)
        query = current.queries.get()
        self.assertEqual(query.coverage, SearchCoverage.COMPLETE)
        self.assertEqual(query.absences.get().previous_observation_id, baseline.observations.get().pk)

    def test_empty_cycle_and_reappearance_keep_the_recorded_absence(self):
        baseline = self.establish_baseline()
        observation = baseline.observations.get()
        self.clock.return_value += timedelta(days=1)
        empty = create_search_run(self.source.pk)
        self.read(empty, PageCoverage.EMPTY)
        empty_query = empty.queries.get()
        self.assertEqual(empty_query.coverage, SearchCoverage.EMPTY)
        self.assertEqual(empty_query.absences.get().previous_observation_id, observation.pk)
        observation.resource.refresh_from_db()
        self.assertEqual(observation.resource.last_observed_at, self.observed_at)

        self.clock.return_value += timedelta(days=1)
        returned = create_search_run(self.source.pk)
        self.read(returned, PageCoverage.COMPLETE, self.reference)
        returned_query = returned.queries.get()
        self.assertEqual(returned_query.comparison_query_id, empty_query.pk)
        self.assertEqual(returned_query.absence_comparison, AbsenceComparison.COMPARABLE)
        self.assertEqual(QueryAbsence.objects.count(), 1)
        self.assertEqual(returned_query.observations.get().resource_id, observation.resource_id)
        observation.resource.refresh_from_db()
        self.assertEqual(observation.resource.last_observed_at, self.clock.return_value)

    def test_partial_and_failed_queries_do_not_record_absences(self):
        self.establish_baseline()
        current = create_search_run(self.source.pk)
        self.read(current, PageCoverage.PARTIAL, self.other_reference, next_position=1)
        query = current.queries.get()
        self.assertEqual(query.absence_comparison, AbsenceComparison.PENDING)
        self.assertEqual(query.position, 1)
        self.assertFalse(QueryAbsence.objects.exists())

        self.read(current, PageCoverage.FAILED, reason=PageReason(
            code=PageReasonCode.INVALID_RESPONSE, detail="Fixture failed.",
        ))
        query.refresh_from_db()
        self.assertEqual(query.coverage, SearchCoverage.FAILED)
        self.assertEqual(query.absence_comparison, AbsenceComparison.PENDING)
        self.assertFalse(QueryAbsence.objects.exists())
        later = create_search_run(self.source.pk)
        self.read(later, PageCoverage.EMPTY)
        self.assertEqual(later.queries.get().absences.get().previous_observation.name, self.reference.name)

    def test_edited_literal_leaves_comparison_insufficient(self):
        baseline = self.establish_baseline()
        self.configured_query.original_text = "  Index.txt  "
        self.configured_query.save(update_fields=["original_text"])
        current = create_search_run(self.source.pk)
        self.read(current, PageCoverage.EMPTY)
        query = current.queries.get()
        self.assertEqual(query.effective_query, "  Index.txt  ")
        self.assertEqual(query.comparison_query_id, baseline.pk)
        self.assertEqual(query.absence_comparison, AbsenceComparison.INSUFFICIENT)
        self.assertFalse(QueryAbsence.objects.exists())

    def test_unknown_historical_scope_cannot_support_an_absence(self):
        baseline = self.establish_baseline(scope=None)
        current = create_search_run(self.source.pk)
        self.read(current, PageCoverage.EMPTY)
        query = current.queries.get()
        self.assertEqual(query.comparison_query_id, baseline.pk)
        self.assertEqual(query.absence_comparison, AbsenceComparison.INSUFFICIENT)
        self.assertFalse(QueryAbsence.objects.exists())

    def test_scope_change_between_pages_cannot_support_an_absence(self):
        baseline = self.establish_baseline()
        current = create_search_run(self.source.pk)
        self.read(current, PageCoverage.PARTIAL, self.other_reference, scope="fixture/other", next_position=1)
        self.read(current, PageCoverage.EMPTY, scope="fixture/public")
        query = current.queries.get()
        self.assertEqual(query.comparison_query_id, baseline.pk)
        self.assertEqual(query.scope_fingerprint, "")
        self.assertEqual(query.absence_comparison, AbsenceComparison.INSUFFICIENT)
        self.assertFalse(QueryAbsence.objects.exists())

    def test_absence_and_checkpoint_roll_back_together(self):
        self.establish_baseline()
        current = create_search_run(self.source.pk)
        query = current.queries.get()
        self.read(current, PageCoverage.PARTIAL, self.other_reference, next_position=1)
        observer = psycopg.connect(**connection.get_connection_params(), autocommit=True)
        self.addCleanup(observer.close)
        save = SearchRunQuery.save

        def committed_state():
            return observer.execute(
                "SELECT position::text, absence_comparison, "
                "(SELECT count(*) FROM inventory_queryabsence) "
                "FROM inventory_searchrunquery WHERE id = %s", [query.pk],
            ).fetchone()

        def fail_after_save(saved_query, **kwargs):
            save(saved_query, **kwargs)
            self.assertEqual(saved_query.absences.count(), 1)
            self.assertEqual(committed_state(), ("1", AbsenceComparison.PENDING, 0))
            raise RuntimeError("Forced rollback after closure")

        with patch.object(SearchRunQuery, "save", autospec=True, side_effect=fail_after_save):
            with self.assertRaisesRegex(RuntimeError, "Forced rollback after closure"):
                self.read(current, PageCoverage.EMPTY)
        self.assertEqual(committed_state(), ("1", AbsenceComparison.PENDING, 0))
        self.read(current, PageCoverage.EMPTY)
        self.assertEqual(committed_state(), (None, AbsenceComparison.COMPARABLE, 1))

    def test_worker_http_uses_approved_scope_and_rejects_a_changed_bucket_filter(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        key_file = Path(scratch.name) / "key"
        key_file.write_bytes(Fernet.generate_key())
        self.enterContext(override_settings(CREDENTIALS_MASTER_KEY_FILE=str(key_file)))
        ciphertext = encrypt_credential("fictitious-token-for-absence")
        CompanySourceCredential.objects.create(company_source=self.source, ciphertext=ciphertext)
        account = MetadataAccount.objects.create(
            provider=Source.GRAYHATWARFARE, alias="fixture-account", monthly_limit=20,
        )
        scope = {
            "company_id": self.source.company_id, "company_query_id": self.configured_query.pk,
            "account_alias": account.alias, "credential_sha256": sha256(ciphertext).hexdigest(),
            "effective_query": self.reference.name, "storage_type": self.reference.storage.storage_type,
            "bucket": self.reference.storage.bucket, "path": self.reference.storage.path,
            "bucket_filter": "fixture.storage.example", "page_limit": 1, "max_offset": 1, "max_requests": 5,
        }
        row = {
            "filename": self.reference.name, "type": scope["storage_type"], "bucket": scope["bucket"],
            "fullPath": scope["path"], "url": self.reference.url,
        }
        client = httpx.Client
        requests = []

        def deliver(*, present, bucket_filter):
            selected = scope | {"bucket_filter": bucket_filter}

            def response(request):
                requests.append(request.url.params["buckets"])
                self.assertEqual(request.method, "GET")
                self.assertEqual(request.url.params["keywords"], self.reference.name)
                files = [row] if present else []
                return httpx.Response(200, json={"meta": {"results": len(files)}, "files": files})

            with (
                override_settings(INVENTORY_REAL_ENABLED=True, INVENTORY_APPROVED_SCOPE=json.dumps([selected])),
                patch("inventory.connectors.grayhatwarfare.httpx.Client", side_effect=lambda **options: client(
                    **(options | {"transport": httpx.MockTransport(response)})
                )),
            ):
                run = start_search(self.source.pk)
                job = ProcrastinateJob.objects.get(task_name=tasks.run_search_page.name, args__search_run_id=run.pk)
                tasks.run_search_page(**job.args)
                tasks.run_search_page(**job.args)
            return run.queries.get()

        bucket_filter = scope["bucket_filter"]
        baseline = deliver(present=True, bucket_filter=bucket_filter)
        comparable = deliver(present=False, bucket_filter=bucket_filter)
        self.assertEqual(comparable.absence_comparison, AbsenceComparison.COMPARABLE)
        self.assertEqual(comparable.absences.get().previous_observation_id, baseline.observations.get().pk)
        returned = deliver(present=True, bucket_filter=bucket_filter)
        another_filter = "different.storage.example"
        changed = deliver(present=False, bucket_filter=another_filter)
        self.assertEqual(changed.absence_comparison, AbsenceComparison.INSUFFICIENT)
        self.assertEqual(changed.comparison_query_id, returned.pk)
        self.assertFalse(changed.absences.exists())
        self.assertEqual(requests, [bucket_filter, bucket_filter, bucket_filter, another_filter])
