from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import json
from queue import Queue
from time import monotonic, sleep
from unittest.mock import Mock, patch

import psycopg
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import connection, connections, transaction
from django.test import TransactionTestCase, override_settings
from procrastinate.contrib.django.models import ProcrastinateJob
from procrastinate.exceptions import ConnectorException

from jobs.testing import clean_created_queue_rows_after_test

from companies.models import Company, CompanyQuery, Source

from .connectors.contracts import (
    NormalizedReference,
    PageCoverage,
    PageReason,
    PageReasonCode,
    PageResult,
    StorageLocation,
)
from .models import Observation, Provenance, Resource, SearchCoverage, SearchRunStatus
from .runner import next_pending_query
from .services import resume_search, start_search
from .tasks import run_search_page


class SearchQueueTests(TransactionTestCase):
    reference = NormalizedReference(
        name="Fixture.txt",
        storage=StorageLocation(storage_type="aws", bucket="fixture-bucket", path="Fixture.txt"),
    )

    def setUp(self):
        clean_created_queue_rows_after_test(self)
        company = Company.objects.create(name="Estela Nácar")
        self.source = company.sources.create(source=Source.GRAYHATWARFARE, enabled=True)
        self.source.queries.create(
            kind=CompanyQuery.Kind.LITERAL, original_text='  "Estela Nácar"  ', enabled=True
        )
        self.observer = psycopg.connect(**connection.get_connection_params(), autocommit=True)
        self.addCleanup(self.observer.close)
        self.addCleanup(self.delete_queue_jobs)

    @staticmethod
    def delete_queue_jobs():
        # Django's test flush skips this unmanaged table.
        with connection.cursor() as cursor:
            cursor.execute(
                "DELETE FROM procrastinate_jobs WHERE task_name = %s", [run_search_page.name]
            )

    @staticmethod
    def queued_jobs():
        return ProcrastinateJob.objects.filter(task_name=run_search_page.name).order_by("pk")

    def observed_state(self):
        with self.observer.cursor() as cursor:
            cursor.execute("SELECT id, status, request_count FROM inventory_searchrun ORDER BY id")
            runs = cursor.fetchall()
            cursor.execute(
                "SELECT position, retry_count, next_retry_at FROM inventory_searchrunquery ORDER BY id"
            )
            checkpoints = [
                (json.loads(position) if position is not None else None, retry_count, retry_at)
                for position, retry_count, retry_at in cursor.fetchall()
            ]
            cursor.execute(
                "SELECT args, status, scheduled_at FROM procrastinate_jobs "
                "WHERE task_name = %s ORDER BY id",
                [run_search_page.name],
            )
            jobs = [
                (json.loads(args), status, scheduled_at)
                for args, status, scheduled_at in cursor.fetchall()
            ]
            cursor.execute("SELECT count(*) FROM inventory_observation")
            observations = cursor.fetchone()[0]
        return runs, checkpoints, jobs, observations

    @staticmethod
    def reader(coverage, **fields):
        return Mock(side_effect=lambda request: PageResult(request=request, coverage=coverage, **fields))

    def test_start_makes_the_run_checkpoint_and_queue_row_visible_together(self):
        before = self.observed_state()
        with transaction.atomic():
            run = start_search(self.source.pk)
            query = next_pending_query(run)
            job = self.queued_jobs().get()
            self.assertEqual(job.args, {
                "search_run_id": run.pk,
                "query_id": query.pk,
                "expected_position": 0,
                "expected_request_count": 0,
            })
            self.assertEqual(self.observed_state(), before)

        self.assertEqual(self.observed_state(), (
            [(run.pk, SearchRunStatus.QUEUED, 0)],
            [(0, 0, None)],
            [(job.args, "todo", None)],
            0,
        ))

    def test_rollback_removes_the_run_checkpoint_and_queue_row(self):
        before = self.observed_state()
        with self.assertRaisesRegex(RuntimeError, "Fixture rollback"):
            with transaction.atomic():
                run = start_search(self.source.pk)
                self.assertEqual(self.queued_jobs().get().args["search_run_id"], run.pk)
                self.assertIsNotNone(next_pending_query(run))
                raise RuntimeError("Fixture rollback")

        self.assertEqual(self.observed_state(), before)

    def test_simultaneous_starts_create_one_active_run_and_queue_row(self):
        backend_pids = Queue()

        def second_start():
            try:
                with transaction.atomic():
                    with connection.cursor() as cursor:
                        cursor.execute("SET LOCAL lock_timeout = '10s'")
                    backend_pids.put(connection.connection.info.backend_pid)
                    start_search(self.source.pk)
            except ValidationError as error:
                return error.code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as executor:
            with transaction.atomic():
                run = start_search(self.source.pk)
                second = executor.submit(second_start)
                second_pid = backend_pids.get(timeout=5)
                first_pid = connection.connection.info.backend_pid
                deadline = monotonic() + 5
                with self.observer.cursor() as cursor:
                    while monotonic() < deadline:
                        cursor.execute("SELECT %s = ANY(pg_blocking_pids(%s))", [first_pid, second_pid])
                        if cursor.fetchone()[0]:
                            break
                        sleep(0.01)
                    else:
                        self.fail("The second start did not wait for the first transaction.")
            self.assertEqual(second.result(timeout=5), "active_search")

        self.assertEqual(list(self.source.search_runs.values_list("pk", "status")), [
            (run.pk, SearchRunStatus.QUEUED),
        ])
        self.assertEqual(self.queued_jobs().get().args["search_run_id"], run.pk)

    def test_page_and_continuation_commit_together_and_ignore_repeated_delivery(self):
        run = start_search(self.source.pk)
        first = self.queued_jobs().get()
        before = self.observed_state()
        reader = self.reader(PageCoverage.PARTIAL, references=(self.reference,), next_position=4)

        with override_settings(INVENTORY_PAGE_READER=reader), transaction.atomic():
            run_search_page(**(first.args | {"expected_position": 10}))
            run_search_page(**(first.args | {"query_id": first.args["query_id"] + 1}))
            reader.assert_not_called()
            run_search_page(**first.args)
            continuation = self.queued_jobs().last()
            self.assertEqual(self.observed_state(), before)

        self.assertEqual(continuation.args, first.args | {
            "expected_position": 4, "expected_request_count": 1,
        })
        after = self.observed_state()
        self.assertEqual(after, (
            [(run.pk, SearchRunStatus.RUNNING, 1)],
            [(4, 0, None)],
            [(first.args, "todo", None), (continuation.args, "todo", None)],
            1,
        ))

        with override_settings(INVENTORY_PAGE_READER=reader):
            run_search_page(**first.args)
        reader.assert_called_once()
        self.assertEqual(self.observed_state(), after)
        self.assertEqual(Resource.objects.count(), 1)
        self.assertEqual(Provenance.objects.count(), 1)

    def test_rejected_continuation_rolls_back_page_and_checkpoint(self):
        start_search(self.source.pk)
        first = self.queued_jobs().get()
        before = self.observed_state()
        reader = self.reader(PageCoverage.PARTIAL, references=(self.reference,), next_position=4)

        with override_settings(INVENTORY_PAGE_READER=reader), transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(
                    "ALTER TABLE procrastinate_jobs "
                    "ADD CONSTRAINT test_reject_inventory_enqueue CHECK (false) NOT VALID"
                )
            with self.assertRaises(ConnectorException) as raised:
                run_search_page(**first.args)
            self.assertIsInstance(raised.exception.__cause__, psycopg.errors.CheckViolation)
            transaction.set_rollback(True)

        reader.assert_called_once()
        self.assertEqual(self.observed_state(), before)
        self.assertFalse(Resource.objects.exists())
        self.assertFalse(Provenance.objects.exists())

    def test_retry_uses_the_persisted_time_and_rejects_the_original_delivery(self):
        run = start_search(self.source.pk)
        first = self.queued_jobs().get()
        now = datetime(2026, 12, 2, 10, tzinfo=UTC)
        reader = self.reader(PageCoverage.FAILED, reason=PageReason(
            code=PageReasonCode.RATE_LIMITED, detail="Fixture rate limit.", retry_after_seconds=80,
        ))
        with (
            override_settings(INVENTORY_PAGE_READER=reader),
            patch("inventory.runner.timezone.now", return_value=now),
        ):
            run_search_page(**first.args)
            retry = self.queued_jobs().last()
            run_search_page(**retry.args)

        reader.assert_called_once()
        run.refresh_from_db()
        query = next_pending_query(run)
        self.assertEqual(run.status, SearchRunStatus.WAITING_RETRY)
        self.assertEqual(query.retry_count, 1)
        self.assertEqual(query.next_retry_at, now + timedelta(seconds=80))
        self.assertEqual(retry.scheduled_at, query.next_retry_at)
        self.assertEqual(retry.args, first.args | {"expected_request_count": 1})

        recovered = self.reader(PageCoverage.EMPTY)
        with (
            override_settings(INVENTORY_PAGE_READER=recovered),
            patch("inventory.runner.timezone.now", return_value=query.next_retry_at),
        ):
            run_search_page(**first.args)
            recovered.assert_not_called()
            run_search_page(**retry.args)
        recovered.assert_called_once()
        run.refresh_from_db()
        self.assertEqual((run.status, run.request_count), (SearchRunStatus.COMPLETED, 2))
        self.assertEqual(self.queued_jobs().count(), 2)

    def test_resume_requeues_the_same_run_and_position_atomically(self):
        run = start_search(self.source.pk)
        first = self.reader(PageCoverage.PARTIAL, next_position=4)
        denied = self.reader(PageCoverage.RESTRICTED, reason=PageReason(
            code=PageReasonCode.ACCESS_DENIED, detail="Fixture access denied.",
        ))
        with override_settings(INVENTORY_PAGE_READER=first):
            run_search_page(**self.queued_jobs().get().args)
        blocked_job = self.queued_jobs().last()
        with override_settings(INVENTORY_PAGE_READER=denied):
            run_search_page(**blocked_job.args)
        before = self.observed_state()
        self.assertEqual(before[0], [(run.pk, SearchRunStatus.PAUSED, 2)])
        self.assertEqual(len(before[2]), 2)

        with self.assertRaisesRegex(RuntimeError, "Fixture rollback"):
            with transaction.atomic():
                self.assertTrue(resume_search(run.pk))
                self.assertEqual(self.queued_jobs().count(), 3)
                self.assertEqual(self.observed_state(), before)
                raise RuntimeError("Fixture rollback")
        self.assertEqual(self.observed_state(), before)

        self.assertTrue(resume_search(run.pk))
        self.assertFalse(resume_search(run.pk))
        resumed_job = self.queued_jobs().last()
        self.assertEqual(resumed_job.args, blocked_job.args | {"expected_request_count": 2})
        self.assertIsNone(resumed_job.scheduled_at)
        self.assertEqual(self.queued_jobs().count(), 3)
        recovered = self.reader(PageCoverage.EMPTY)
        with override_settings(INVENTORY_PAGE_READER=recovered):
            run_search_page(**blocked_job.args)
            recovered.assert_not_called()
            run_search_page(**resumed_job.args)
        recovered.assert_called_once()
        run.refresh_from_db()
        self.assertEqual(run.status, SearchRunStatus.COMPLETED)

    def test_two_pages_run_through_the_worker_with_an_injected_reader(self):
        run = start_search(self.source.pk)

        def fake_reader(request):
            if request.position == 0:
                return PageResult(
                    request=request, coverage=PageCoverage.PARTIAL,
                    next_position=4, references=(self.reference,),
                )
            return PageResult(request=request, coverage=PageCoverage.EMPTY)

        reader = Mock(side_effect=fake_reader)
        with override_settings(INVENTORY_PAGE_READER=reader):
            call_command("procrastinate", "worker", "--one-shot", "--queues=inventory")

        self.assertEqual([call.args[0].position for call in reader.call_args_list], [0, 4])
        self.assertEqual(list(self.queued_jobs().values_list("status", flat=True)), [
            "succeeded", "succeeded",
        ])
        run.refresh_from_db()
        self.assertEqual(
            (run.status, run.coverage), (SearchRunStatus.COMPLETED, SearchCoverage.COMPLETE)
        )
        self.assertEqual(Observation.objects.count(), 1)

    def test_default_worker_reader_pauses_the_search(self):
        run = start_search(self.source.pk)
        run_search_page(**self.queued_jobs().get().args)

        run.refresh_from_db()
        self.assertEqual((run.status, run.reason_code), (SearchRunStatus.PAUSED, "access_denied"))
        self.assertEqual(self.queued_jobs().count(), 1)
