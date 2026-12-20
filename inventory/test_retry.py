from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch

from django.test import SimpleTestCase, TransactionTestCase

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
from .models import Resource, SearchCoverage, SearchRun, SearchRunStatus
from .retry import decide_retry
from .runner import (
    create_search_run,
    last_complete_at,
    next_pending_query,
    resume_paused_search,
    run_next_page,
    run_next_page_with_retry,
)


_NOW = datetime(2026, 12, 1, 10, tzinfo=UTC)


class RetryDecisionTests(SimpleTestCase):
    def test_explicit_restrictions_pause_and_invalid_or_unknown_causes_fail(self):
        for code, status in (
            (PageReasonCode.PLAN_LIMIT, SearchRunStatus.PAUSED),
            (PageReasonCode.FILTER_RESTRICTION, SearchRunStatus.PAUSED),
            (PageReasonCode.INVALID_RESPONSE, SearchRunStatus.FAILED),
            (PageReasonCode.UNKNOWN, SearchRunStatus.FAILED),
        ):
            with self.subTest(code=code):
                reason = PageReason(code=code, detail="Fixture reason.", http_status=429)
                decision = decide_retry(
                    reason, source_id=Source.GRAYHATWARFARE, failed_attempts=1, now=_NOW
                )
                self.assertEqual(decision.status, status)
                self.assertIsNone(decision.next_retry_at)
                self.assertIn(reason.detail, decision.detail)
                if code == PageReasonCode.UNKNOWN:
                    self.assertIn("could not be classified", decision.detail)

    def test_retry_after_can_exceed_local_backoff_cap(self):
        reason = PageReason(
            code=PageReasonCode.RATE_LIMITED,
            detail="Fixture rate limit.",
            http_status=429,
            retry_after_seconds=900,
        )
        decision = decide_retry(
            reason, source_id=Source.GRAYHATWARFARE, failed_attempts=5, now=_NOW
        )
        self.assertEqual(decision.status, SearchRunStatus.WAITING_RETRY)
        self.assertEqual(decision.next_retry_at, _NOW + timedelta(seconds=900))

    def test_unrepresentable_retry_time_leaves_no_earlier_retry(self):
        reason = PageReason(
            code=PageReasonCode.RATE_LIMITED,
            detail="Fixture rate limit.",
            retry_after_seconds=10**30,
        )
        decision = decide_retry(
            reason, source_id=Source.GRAYHATWARFARE, failed_attempts=1, now=_NOW
        )
        self.assertEqual(decision.status, SearchRunStatus.FAILED)
        self.assertIsNone(decision.next_retry_at)
        self.assertIn("supported date range", decision.detail)


class SearchRetryTests(TransactionTestCase):
    unavailable = PageReason(
        code=PageReasonCode.TRANSIENT_ERROR, detail="Fixture service unavailable.", http_status=503
    )
    reference = NormalizedReference(
        name="Ficha-21.txt",
        storage=StorageLocation(
            storage_type="aws", bucket="inventario-ejemplo", path="Guías/Ficha-21.txt"
        ),
    )

    def setUp(self):
        clean_created_queue_rows_after_test(self)
        company = Company.objects.create(name="Bruma Nácar")
        self.source = company.sources.create(source=Source.GRAYHATWARFARE, enabled=True)
        self.source.queries.create(
            kind=CompanyQuery.Kind.LITERAL, original_text='"Bruma Nácar"', enabled=True
        )
        self.now = _NOW
        clock = patch("inventory.runner.timezone.now", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)

    @staticmethod
    def reader(coverage, **fields):
        return Mock(side_effect=lambda request: PageResult(request=request, coverage=coverage, **fields))

    def test_503_retries_grow_to_the_cap_then_stop(self):
        run = create_search_run(self.source.pk)
        reader = self.reader(PageCoverage.FAILED, reason=self.unavailable)

        for attempts, seconds in enumerate((30, 60, 120, 240, 300), start=1):
            with self.subTest(attempts=attempts):
                run_next_page_with_retry(run.pk, reader)
                run.refresh_from_db()
                query = next_pending_query(run)
                self.assertEqual(run.status, SearchRunStatus.WAITING_RETRY)
                self.assertEqual(run.request_count, attempts)
                self.assertEqual(run.coverage, SearchCoverage.FAILED)
                self.assertEqual(query.retry_count, attempts)
                self.assertEqual(query.position, 0)
                self.assertEqual(query.next_retry_at, self.now + timedelta(seconds=seconds))
                self.assertEqual(query.reason_code, PageReasonCode.TRANSIENT_ERROR.value)
                self.assertEqual(run.reason_code, query.reason_code)
                self.assertEqual(run.reason_detail, self.unavailable.detail)
                self.assertIsNone(run.finished_at)
                self.assertIsNone(last_complete_at(self.source.pk))
                self.now = query.next_retry_at

        run_next_page_with_retry(run.pk, reader)
        run.refresh_from_db()
        query = next_pending_query(run)
        self.assertEqual(run.status, SearchRunStatus.FAILED)
        self.assertEqual(run.request_count, 6)
        self.assertEqual(query.retry_count, 6)
        self.assertIsNone(query.next_retry_at)
        self.assertEqual(run.finished_at, self.now)
        self.assertEqual(run.reason_detail, query.reason_detail)
        self.assertIn("retry limit", query.reason_detail)
        self.assertIsNone(last_complete_at(self.source.pk))

        self.now += timedelta(days=1)
        self.assertIsNone(run_next_page_with_retry(run.pk, reader))
        self.assertFalse(resume_paused_search(run.pk))
        self.assertEqual(reader.call_count, 6)

    def test_429_waits_at_least_retry_after_and_preserves_ambiguity(self):
        run = create_search_run(self.source.pk)
        reason = PageReason(
            code=PageReasonCode.RATE_LIMITED,
            detail="Fixture rate limit.",
            http_status=429,
            retry_after_seconds=120,
        )
        run_next_page_with_retry(run.pk, self.reader(PageCoverage.FAILED, reason=reason))
        run.refresh_from_db()
        query = next_pending_query(run)
        due_at = self.now + timedelta(seconds=120)
        self.assertEqual(query.next_retry_at, due_at)
        self.assertEqual(run.reason_code, PageReasonCode.RATE_LIMITED.value)
        self.assertIn("does not establish whether the account quota is exhausted", run.reason_detail)
        self.assertFalse(resume_paused_search(run.pk))

        recovered = self.reader(PageCoverage.EMPTY)
        self.now = due_at - timedelta(microseconds=1)
        self.assertIsNone(run_next_page_with_retry(run.pk, recovered))
        self.assertIsNone(run_next_page(run.pk, recovered))
        recovered.assert_not_called()
        run.refresh_from_db()
        self.assertEqual(run.status, SearchRunStatus.WAITING_RETRY)
        self.assertEqual(run.request_count, 1)

        self.now = due_at
        run_next_page_with_retry(run.pk, recovered)
        recovered.assert_called_once()
        self.assertEqual(recovered.call_args.args[0].position, 0)
        run.refresh_from_db()
        self.assertEqual((run.status, run.coverage), (SearchRunStatus.COMPLETED, SearchCoverage.EMPTY))
        self.assertEqual(run.request_count, 2)
        self.assertEqual(run.reason_code, "")
        self.assertEqual(run.reason_detail, "")
        query.refresh_from_db()
        self.assertEqual(query.retry_count, 0)
        self.assertIsNone(query.next_retry_at)

    def test_quota_and_revocation_pause_until_explicit_resume_at_the_same_position(self):
        previous = create_search_run(self.source.pk)
        first_result = self.reader(PageCoverage.COMPLETE, references=(self.reference,))
        run_next_page_with_retry(previous.pk, first_result)
        last_finish = self.now
        for reason in (
            PageReason(code=PageReasonCode.QUOTA_EXHAUSTED, detail="Fixture quota exhausted."),
            PageReason(
                code=PageReasonCode.ACCESS_DENIED, detail="Fixture credential revoked.", http_status=403
            ),
        ):
            with self.subTest(reason=reason.code):
                self.now += timedelta(minutes=1)
                run = create_search_run(self.source.pk)
                first_page = self.reader(PageCoverage.PARTIAL, next_position=4)
                run_next_page_with_retry(run.pk, first_page)
                blocked = self.reader(PageCoverage.RESTRICTED, reason=reason)
                run_next_page_with_retry(run.pk, blocked)

                run.refresh_from_db()
                query = next_pending_query(run)
                self.assertEqual((run.status, run.coverage), (SearchRunStatus.PAUSED, SearchCoverage.PARTIAL))
                self.assertEqual(run.reason_code, reason.code.value)
                self.assertEqual(query.reason_code, reason.code.value)
                self.assertEqual(run.reason_detail, reason.detail)
                self.assertEqual(query.position, 4)
                self.assertEqual(query.retry_count, 1)
                self.assertIsNone(query.next_retry_at)
                self.assertIsNone(run.finished_at)
                self.assertEqual(last_complete_at(self.source.pk), last_finish)

                self.now += timedelta(days=1)
                recovered = self.reader(PageCoverage.EMPTY)
                self.assertIsNone(run_next_page_with_retry(run.pk, recovered))
                self.assertIsNone(run_next_page(run.pk, recovered))
                recovered.assert_not_called()

                self.assertTrue(resume_paused_search(run.pk))
                run.refresh_from_db()
                query.refresh_from_db()
                self.assertEqual(run.status, SearchRunStatus.QUEUED)
                self.assertEqual(run.reason_code, reason.code.value)
                self.assertEqual(query.position, 4)
                self.assertEqual(query.retry_count, 0)
                run_next_page_with_retry(run.pk, recovered)
                self.assertEqual(recovered.call_args.args[0].position, 4)
                run.refresh_from_db()
                self.assertEqual(run.status, SearchRunStatus.COMPLETED)
                self.assertEqual(run.request_count, 3)
                self.assertEqual(run.reason_code, "")
                self.assertEqual(Resource.objects.count(), 1)
                self.assertEqual(last_complete_at(self.source.pk), self.now)
                last_finish = self.now

    def test_successful_page_resets_retry_count_before_next_position(self):
        run = create_search_run(self.source.pk)
        failure = self.reader(PageCoverage.FAILED, reason=self.unavailable)
        run_next_page_with_retry(run.pk, failure)
        self.now += timedelta(seconds=30)
        success = self.reader(PageCoverage.PARTIAL, references=(self.reference,), next_position=1)
        run_next_page_with_retry(run.pk, success)
        self.assertEqual(success.call_args.args[0].position, 0)
        query = next_pending_query(run)
        self.assertEqual(query.retry_count, 0)
        self.assertIsNone(query.next_retry_at)

        run_next_page_with_retry(run.pk, failure)
        run.refresh_from_db()
        query.refresh_from_db()
        self.assertEqual(failure.call_args.args[0].position, 1)
        self.assertEqual(query.retry_count, 1)
        self.assertEqual(query.next_retry_at, self.now + timedelta(seconds=30))
        self.assertEqual(run.coverage, SearchCoverage.PARTIAL)
        self.assertEqual(Resource.objects.count(), 1)

    def test_retry_outcome_rolls_back_with_the_run_update(self):
        run = create_search_run(self.source.pk)
        save = SearchRun.save

        def fail_when_saving_run(instance, **kwargs):
            save(instance, **kwargs)
            if instance.status == SearchRunStatus.WAITING_RETRY:
                raise RuntimeError("Fixture run update failed")

        with patch.object(SearchRun, "save", autospec=True, side_effect=fail_when_saving_run):
            with self.assertRaisesRegex(RuntimeError, "Fixture run update failed"):
                run_next_page_with_retry(
                    run.pk, self.reader(PageCoverage.FAILED, reason=self.unavailable)
                )

        run.refresh_from_db()
        query = next_pending_query(run)
        self.assertEqual(run.status, SearchRunStatus.RUNNING)
        self.assertEqual(run.request_count, 1)
        self.assertEqual(query.coverage, SearchCoverage.PENDING)
        self.assertEqual(query.reason_code, "")
        self.assertEqual(query.retry_count, 0)
        self.assertIsNone(query.next_retry_at)
