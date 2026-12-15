from datetime import UTC, datetime, timedelta

from django.db import IntegrityError, transaction
from django.db.models import F
from django.db.models.deletion import ProtectedError
from django.test import TestCase

from companies.models import Company, CompanyQuery, Source

from .connectors.contracts import PageReasonCode
from .models import SearchCoverage, SearchRun, SearchRunQuery, SearchRunStatus


class SearchRunTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.bruma = Company.objects.create(name="Bruma Nácar")
        cls.source = cls.bruma.sources.create(source=Source.GRAYHATWARFARE, enabled=True)

    def test_database_locks_company_source_while_a_run_can_continue(self):
        run = SearchRun.objects.create(company_source=self.source)
        for status in (
            SearchRunStatus.QUEUED,
            SearchRunStatus.RUNNING,
            SearchRunStatus.WAITING_RETRY,
            SearchRunStatus.PAUSED,
        ):
            with self.subTest(status=status):
                SearchRun.objects.filter(pk=run.pk).update(status=status)
                with self.assertRaises(IntegrityError) as error, transaction.atomic():
                    SearchRun.objects.create(company_source=self.source)
                self.assertEqual(
                    error.exception.__cause__.diag.constraint_name,
                    "unique_active_search_run_per_source",
                )
        self.assertEqual(self.source.search_runs.count(), 1)

    def test_company_and_source_define_the_scope_of_exclusivity(self):
        orla = Company.objects.create(name="Orla Junco")
        orla_source = orla.sources.create(source=Source.GRAYHATWARFARE, enabled=True)
        bruma_other_source = self.bruma.sources.create(source=Source.GITHUB, enabled=True)

        for source in (self.source, orla_source, bruma_other_source):
            SearchRun.objects.create(company_source=source)

        self.assertEqual(SearchRun.objects.filter(status=SearchRunStatus.QUEUED).count(), 3)

    def test_terminal_states_release_exclusivity_and_keep_run_history(self):
        run = SearchRun.objects.create(company_source=self.source)
        for status in (SearchRunStatus.COMPLETED, SearchRunStatus.FAILED):
            with self.subTest(status=status):
                run.status = status
                run.save(update_fields=["status"])
                run = SearchRun.objects.create(company_source=self.source)

        self.assertCountEqual(
            self.source.search_runs.values_list("status", flat=True),
            (SearchRunStatus.COMPLETED, SearchRunStatus.FAILED, SearchRunStatus.QUEUED),
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.source.search_runs.filter(status=SearchRunStatus.FAILED).update(
                status=SearchRunStatus.QUEUED
            )

    def test_unknown_status_cannot_bypass_exclusivity(self):
        with self.assertRaises(IntegrityError) as error, transaction.atomic():
            SearchRun.objects.create(company_source=self.source, status="unknown")
        self.assertEqual(error.exception.__cause__.diag.constraint_name, "known_search_run_status")

    def test_run_protects_its_company_source(self):
        run = SearchRun.objects.create(company_source=self.source)

        with self.assertRaises(ProtectedError) as error:
            self.source.delete()
        self.assertIn(run, error.exception.protected_objects)


class SearchRunQueryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="Bruma Nácar")
        cls.source = cls.company.sources.create(source=Source.GRAYHATWARFARE, enabled=True)
        cls.search_run = SearchRun.objects.create(company_source=cls.source)
        cls.company_query = cls.source.queries.create(
            kind=CompanyQuery.Kind.TEMPLATE,
            original_text='  "{empresa}" "{dominio}"  ',
            enabled=True,
        )
        cls.snapshot = cls.search_run.queries.create(
            company_query=cls.company_query,
            kind=cls.company_query.kind,
            original_text=cls.company_query.original_text,
            effective_query='  "Bruma Nácar" "bruma-nacar.example"  ',
            position=0,
        )

    def test_history_retains_exact_type_text_and_run_source_after_an_edit(self):
        other_source = self.company.sources.create(source=Source.GITHUB, enabled=True)
        CompanyQuery.objects.filter(pk=self.company_query.pk).update(
            company_source=other_source,
            kind=CompanyQuery.Kind.LITERAL,
            original_text="A different query",
        )

        saved = SearchRunQuery.objects.select_related("search_run").get(pk=self.snapshot.pk)
        self.assertEqual(saved.company_query_id, self.company_query.pk)
        self.assertEqual(saved.search_run.company_source_id, self.source.pk)
        self.assertEqual(saved.kind, CompanyQuery.Kind.TEMPLATE)
        self.assertEqual(saved.original_text, '  "{empresa}" "{dominio}"  ')
        self.assertEqual(saved.effective_query, '  "Bruma Nácar" "bruma-nacar.example"  ')

    def test_progress_and_retry_fields_can_be_reloaded_with_the_request_counter(self):
        self.snapshot.refresh_from_db()
        self.assertEqual(self.snapshot.position, 0)
        self.assertIsInstance(self.snapshot.position, int)
        self.assertEqual(self.search_run.request_count, 0)

        started_at = datetime(2026, 11, 30, 9, tzinfo=UTC)
        retry_at = started_at + timedelta(seconds=120)
        SearchRun.objects.filter(pk=self.search_run.pk).update(
            status=SearchRunStatus.WAITING_RETRY,
            coverage=SearchCoverage.PARTIAL,
            started_at=started_at,
            reason_code=PageReasonCode.RATE_LIMITED.value,
            reason_detail="Temporary request rate limit.",
            request_count=F("request_count") + 2,
        )
        self.search_run.queries.filter(pk=self.snapshot.pk).update(
            position="page-2",
            coverage=SearchCoverage.PARTIAL,
            pages_processed=1,
            reference_count=1,
            retry_count=1,
            next_retry_at=retry_at,
            reason_code=PageReasonCode.RATE_LIMITED.value,
            reason_detail="Retry after the reported wait.",
        )

        self.search_run.refresh_from_db()
        self.snapshot.refresh_from_db()
        self.assertEqual(self.search_run.status, SearchRunStatus.WAITING_RETRY)
        self.assertEqual(self.search_run.coverage, SearchCoverage.PARTIAL)
        self.assertEqual(self.search_run.started_at, started_at)
        self.assertIsNone(self.search_run.finished_at)
        self.assertEqual(self.search_run.request_count, 2)
        self.assertEqual(self.search_run.reason_code, PageReasonCode.RATE_LIMITED.value)
        self.assertEqual(self.search_run.reason_detail, "Temporary request rate limit.")
        self.assertEqual(self.snapshot.position, "page-2")
        self.assertEqual(self.snapshot.coverage, SearchCoverage.PARTIAL)
        self.assertEqual(self.snapshot.pages_processed, 1)
        self.assertEqual(self.snapshot.reference_count, 1)
        self.assertEqual(self.snapshot.retry_count, 1)
        self.assertEqual(self.snapshot.next_retry_at, retry_at)
        self.assertEqual(self.snapshot.reason_code, PageReasonCode.RATE_LIMITED.value)
        self.assertEqual(self.snapshot.reason_detail, "Retry after the reported wait.")

    def test_each_configured_query_has_one_snapshot_per_run(self):
        with self.assertRaises(IntegrityError) as error, transaction.atomic():
            self.search_run.queries.create(
                company_query=self.company_query,
                kind=self.snapshot.kind,
                original_text=self.snapshot.original_text,
                effective_query=self.snapshot.effective_query,
            )
        self.assertEqual(error.exception.__cause__.diag.constraint_name, "unique_query_per_search_run")

    def test_snapshot_protects_its_run_and_configured_query(self):
        for parent in (self.search_run, self.company_query):
            with self.subTest(parent=type(parent).__name__):
                with self.assertRaises(ProtectedError) as error:
                    parent.delete()
                self.assertIn(self.snapshot, error.exception.protected_objects)
