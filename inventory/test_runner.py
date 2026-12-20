from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch

from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TransactionTestCase

from jobs.testing import clean_created_queue_rows_after_test

from companies.models import Company, CompanyQuery, Source

from .connectors.contracts import (
    NormalizedReference,
    PageCoverage,
    PageReason,
    PageReasonCode,
    PageRequest,
    PageResult,
    StorageLocation,
)
from .models import Observation, Provenance, Resource, SearchCoverage, SearchRun, SearchRunStatus
from .runner import create_search_run, last_complete_at, next_pending_query, run_next_page


class SearchRunnerTests(TransactionTestCase):
    previous_finish = datetime(2026, 11, 30, 8, tzinfo=UTC)
    current_finish = previous_finish + timedelta(days=1)
    reference = NormalizedReference(
        name="Ficha-21.txt",
        storage=StorageLocation(
            storage_type="aws", bucket="inventario-ejemplo", path="Guías/Ficha-21.txt"
        ),
    )
    next_reference = replace(
        reference, name="Ficha-22.txt", storage=replace(reference.storage, path="Guías/Ficha-22.txt")
    )
    unavailable = PageReason(
        code=PageReasonCode.TRANSIENT_ERROR, detail="Fixture service unavailable.", http_status=503
    )
    denied = PageReason(
        code=PageReasonCode.ACCESS_DENIED, detail="Fixture access denied.", http_status=403
    )

    def setUp(self):
        clean_created_queue_rows_after_test(self)
        self.company = Company.objects.create(name="Bruma Nácar")
        self.source = self.company.sources.create(source=Source.GRAYHATWARFARE, enabled=True)
        self.query = self.source.queries.create(
            kind=CompanyQuery.Kind.LITERAL, original_text='  "Bruma Nácar" "Ficha"  ', enabled=True
        )

    @staticmethod
    def reader(coverage, **fields):
        return Mock(side_effect=lambda request: PageResult(request=request, coverage=coverage, **fields))

    def complete_previous_cycle(self):
        run = create_search_run(self.source.pk)
        with patch("inventory.runner.timezone.now", return_value=self.previous_finish):
            run_next_page(run.pk, self.reader(PageCoverage.COMPLETE, references=(self.reference,)))
        return run

    def test_completes_paginated_run_with_data_and_keeps_earlier_page(self):
        run = create_search_run(self.source.pk)
        first = self.reader(PageCoverage.PARTIAL, references=(self.reference,), next_position=4)
        run_next_page(run.pk, first)
        first.assert_called_once_with(
            PageRequest(
                source_id=self.source.source, effective_query=self.query.original_text, position=0
            )
        )
        run.refresh_from_db()
        self.assertEqual((run.status, run.coverage), (SearchRunStatus.RUNNING, SearchCoverage.PARTIAL))
        self.assertIsNotNone(run.started_at)
        started_at = run.started_at
        self.assertEqual(next_pending_query(run).position, 4)
        self.assertIsNone(last_complete_at(self.source.pk))

        final = self.reader(PageCoverage.EMPTY)
        run_next_page(run.pk, final)
        self.assertEqual(final.call_args.args[0].position, 4)
        run.refresh_from_db()
        self.assertEqual((run.status, run.coverage), (SearchRunStatus.COMPLETED, SearchCoverage.COMPLETE))
        self.assertEqual(run.request_count, 2)
        self.assertEqual(run.started_at, started_at)
        self.assertGreaterEqual(run.finished_at, started_at)
        self.assertEqual(last_complete_at(self.source.pk), run.finished_at)
        self.assertIsNone(next_pending_query(run))
        self.assertEqual(Provenance.objects.count(), 1)

        final.reset_mock()
        self.assertIsNone(run_next_page(run.pk, final))
        final.assert_not_called()
        saved = SearchRun.objects.get(pk=run.pk)
        self.assertEqual(saved.finished_at, run.finished_at)
        self.assertEqual(saved.request_count, 2)

    def test_valid_empty_cycle_advances_finish_time_and_keeps_previous_inventory(self):
        self.complete_previous_cycle()
        resource = Resource.objects.get()
        run = create_search_run(self.source.pk)
        self.source.queries.create(
            kind=CompanyQuery.Kind.LITERAL, original_text='"Otra ficha"', enabled=True
        )
        empty = self.reader(PageCoverage.EMPTY)
        with patch("inventory.runner.timezone.now", return_value=self.current_finish):
            run_next_page(run.pk, empty)

        run.refresh_from_db()
        self.assertEqual((run.status, run.coverage), (SearchRunStatus.COMPLETED, SearchCoverage.EMPTY))
        self.assertEqual(last_complete_at(self.source.pk), self.current_finish)
        self.assertIsNone(next_pending_query(run))
        self.assertEqual(run.request_count, 1)
        self.assertEqual(list(Resource.objects.values_list("pk", "last_observed_at")), [
            (resource.pk, self.previous_finish),
        ])
        self.assertEqual(Observation.objects.count(), 1)

    def test_finishing_a_query_keeps_the_next_snapshot_pending(self):
        template = self.source.queries.create(
            kind=CompanyQuery.Kind.TEMPLATE, original_text=' "{empresa}" "Guía" ', enabled=True
        )
        self.source.queries.create(kind=CompanyQuery.Kind.LITERAL, original_text='"Disabled"')
        run = create_search_run(self.source.pk)
        template.original_text = '"Changed after start"'
        template.save(update_fields=["original_text"])
        first = self.reader(PageCoverage.COMPLETE, references=(self.reference,))

        run_next_page(run.pk, first)
        run.refresh_from_db()
        self.assertEqual((run.status, run.coverage), (SearchRunStatus.RUNNING, SearchCoverage.PARTIAL))
        self.assertEqual(run.queries.count(), 2)
        self.assertIsNone(run.finished_at)
        self.assertIsNone(last_complete_at(self.source.pk))
        pending = next_pending_query(run)
        self.assertEqual(pending.company_query_id, template.pk)
        self.assertEqual(pending.position, 0)
        self.assertEqual(pending.original_text, ' "{empresa}" "Guía" ')
        self.assertEqual(pending.effective_query, ' "Bruma Nácar" "Guía" ')
        self.assertEqual(pending.coverage, SearchCoverage.PENDING)

        second = self.reader(PageCoverage.EMPTY)
        run_next_page(run.pk, second)
        second.assert_called_once_with(
            PageRequest(source_id=self.source.source, effective_query=pending.effective_query, position=0)
        )
        run.refresh_from_db()
        self.assertEqual((run.status, run.coverage), (SearchRunStatus.COMPLETED, SearchCoverage.COMPLETE))
        self.assertEqual(last_complete_at(self.source.pk), run.finished_at)

    def test_blocked_read_preserves_previous_cycle_and_resumes_at_confirmed_position(self):
        self.complete_previous_cycle()
        run = create_search_run(self.source.pk)
        run_next_page(run.pk, self.reader(PageCoverage.PARTIAL, next_position=1))
        failure = self.reader(PageCoverage.FAILED, reason=self.unavailable)
        result = run_next_page(run.pk, failure)
        self.assertEqual(result.reason.http_status, 503)

        run.refresh_from_db()
        self.assertEqual(run.coverage, SearchCoverage.PARTIAL)
        self.assertEqual(run.reason_code, PageReasonCode.TRANSIENT_ERROR.value)
        self.assertEqual(run.reason_detail, self.unavailable.detail)
        self.assertIsNone(run.finished_at)
        self.assertEqual(last_complete_at(self.source.pk), self.previous_finish)
        pending = next_pending_query(run)
        self.assertEqual((pending.position, pending.coverage), (1, SearchCoverage.FAILED))
        self.assertEqual(pending.pages_processed, 1)
        self.assertEqual(Resource.objects.get().last_observed_at, self.previous_finish)

        recovered = self.reader(PageCoverage.COMPLETE, references=(self.next_reference,))
        with patch("inventory.runner.timezone.now", return_value=self.current_finish):
            run_next_page(run.pk, recovered)

        self.assertEqual(recovered.call_args.args[0].position, 1)
        run.refresh_from_db()
        self.assertEqual((run.status, run.coverage), (SearchRunStatus.COMPLETED, SearchCoverage.COMPLETE))
        self.assertEqual(run.reason_code, "")
        self.assertEqual(run.request_count, 3)
        self.assertEqual(last_complete_at(self.source.pk), self.current_finish)
        self.assertEqual(Resource.objects.count(), 2)

    def test_reader_interruption_keeps_the_committed_page_and_its_checkpoint(self):
        self.complete_previous_cycle()
        run = create_search_run(self.source.pk)
        first = self.reader(PageCoverage.PARTIAL, references=(self.next_reference,), next_position=1)
        run_next_page(run.pk, first)

        def interrupted(request):
            self.assertFalse(connection.in_atomic_block)
            self.assertEqual(request.position, 1)
            self.assertEqual(SearchRun.objects.get(pk=run.pk).request_count, 2)
            raise RuntimeError("Fixture interruption")

        with self.assertRaisesRegex(RuntimeError, "Fixture interruption"):
            run_next_page(run.pk, interrupted)

        run.refresh_from_db()
        self.assertEqual(run.coverage, SearchCoverage.PARTIAL)
        self.assertEqual(next_pending_query(run).position, 1)
        self.assertEqual(last_complete_at(self.source.pk), self.previous_finish)
        self.assertEqual(Resource.objects.count(), 2)
        self.assertEqual(Provenance.objects.count(), 2)

    def test_initial_failures_and_restrictions_are_distinct_from_empty_success(self):
        run = create_search_run(self.source.pk)
        for page_coverage, run_coverage, reason in (
            (PageCoverage.FAILED, SearchCoverage.FAILED, self.unavailable),
            (PageCoverage.RESTRICTED, SearchCoverage.RESTRICTED, self.denied),
            (PageCoverage.FAILED, SearchCoverage.FAILED, self.unavailable),
        ):
            with self.subTest(coverage=page_coverage):
                result = run_next_page(run.pk, self.reader(page_coverage, reason=reason))
                run.refresh_from_db()
                self.assertEqual(run.coverage, run_coverage)
                self.assertEqual(run.reason_code, reason.code.value)
                self.assertEqual(result.reason, reason)
                self.assertEqual(next_pending_query(run).position, 0)
                self.assertIsNone(run.finished_at)
                self.assertIsNone(last_complete_at(self.source.pk))
        self.assertEqual(run.request_count, 3)
        self.assertFalse(Resource.objects.exists())

    def test_cursor_source_starts_from_null_and_last_complete_is_scoped_to_company_source(self):
        self.complete_previous_cycle()
        other_source = self.company.sources.create(source=Source.GITHUB, enabled=True)
        other_company = Company.objects.create(name="Orla Junco")
        another_source = other_company.sources.create(source=Source.GRAYHATWARFARE, enabled=True)
        other_source.queries.create(
            kind=CompanyQuery.Kind.LITERAL, original_text='"Fixture cursor"', enabled=True
        )
        self.assertIsNone(last_complete_at(other_source.pk))
        self.assertIsNone(last_complete_at(another_source.pk))
        run = create_search_run(other_source.pk)
        first = self.reader(PageCoverage.PARTIAL, next_position="page-two")
        run_next_page(run.pk, first)
        self.assertIsNone(first.call_args.args[0].position)
        self.assertEqual(next_pending_query(run).position, "page-two")
        with patch("inventory.runner.timezone.now", return_value=self.current_finish):
            run_next_page(run.pk, self.reader(PageCoverage.EMPTY))
        self.assertEqual(last_complete_at(other_source.pk), self.current_finish)
        self.assertEqual(last_complete_at(self.source.pk), self.previous_finish)
        self.assertIsNone(last_complete_at(another_source.pk))

    def test_stale_response_cannot_overwrite_a_newer_result_at_the_same_position(self):
        run = create_search_run(self.source.pk)

        def older_read(request):
            # A second read returns first, leaving the same position pending.
            newer = self.reader(PageCoverage.RESTRICTED, reason=self.denied)
            run_next_page(run.pk, newer)
            return PageResult(request=request, coverage=PageCoverage.FAILED, reason=self.unavailable)

        self.assertIsNone(run_next_page(run.pk, older_read))
        run.refresh_from_db()
        self.assertEqual(run.coverage, SearchCoverage.RESTRICTED)
        self.assertEqual(run.reason_code, PageReasonCode.ACCESS_DENIED.value)
        self.assertEqual(run.request_count, 2)
        self.assertEqual(next_pending_query(run).position, 0)

    def test_page_and_query_completion_roll_back_when_saving_run_fails(self):
        run = create_search_run(self.source.pk)
        save = SearchRun.save

        def fail_when_saving_coverage(instance, **kwargs):
            save(instance, **kwargs)
            if "coverage" in kwargs["update_fields"]:
                raise RuntimeError("Fixture run write interruption")

        with patch.object(SearchRun, "save", autospec=True, side_effect=fail_when_saving_coverage):
            with self.assertRaisesRegex(RuntimeError, "Fixture run write interruption"):
                run_next_page(
                    run.pk, self.reader(PageCoverage.COMPLETE, references=(self.reference,))
                )

        run.refresh_from_db()
        self.assertEqual(run.request_count, 1)
        self.assertEqual(run.coverage, SearchCoverage.PENDING)
        pending = next_pending_query(run)
        self.assertEqual((pending.position, pending.coverage), (0, SearchCoverage.PENDING))
        self.assertFalse(Resource.objects.exists())
        self.assertFalse(Provenance.objects.exists())
        self.assertIsNone(last_complete_at(self.source.pk))

    def test_source_without_enabled_queries_cannot_create_an_empty_success(self):
        self.source.queries.update(enabled=False)
        with self.assertRaises(ValidationError) as error:
            create_search_run(self.source.pk)
        self.assertEqual(error.exception.code, "no_enabled_queries")
        self.assertFalse(self.source.search_runs.exists())
        self.assertIsNone(last_complete_at(self.source.pk))
