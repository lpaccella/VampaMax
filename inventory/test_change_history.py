from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Barrier
from unittest.mock import patch

import psycopg
from django.db import connection, connections
from django.test import TransactionTestCase

from jobs.testing import clean_created_queue_rows_after_test

from companies.models import Company, CompanyQuery, Source

from .changes import ChangeKind
from .connectors.contracts import (
    NormalizedReference,
    PageCoverage,
    PageRequest,
    PageResult,
    StorageLocation,
)
from .models import (
    MonitorCycle,
    MonitorParticipation,
    MonitorParticipationStatus,
    Observation,
    Provenance,
    Resource,
    ResourceChange,
    SearchCoverage,
    SearchRunOrigin,
    SearchRunQuery,
    SearchRunStatus,
)
from .persistence import persist_page


class ChangeHistoryTests(TransactionTestCase):
    baseline_at = datetime(2027, 2, 1, 9, tzinfo=UTC)
    next_at = datetime(2027, 2, 2, 9, tzinfo=UTC)
    reference = NormalizedReference(
        name=" Contact sheet ",
        storage=StorageLocation(
            storage_type="aws", bucket="fixture", path="Guides/Contact sheet.txt"
        ),
        modified_at=datetime(2027, 1, 10, tzinfo=UTC),
        size_bytes=100,
        url="https://example.test/Guides/Contact%20sheet.txt",
        provider_id="00042",
        provider_bucket_id="00007",
        attribution_evidence=(" Contact team ",),
    )
    published_at = datetime(2027, 1, 15, tzinfo=UTC)

    def setUp(self):
        clean_created_queue_rows_after_test(self)
        self.company = Company.objects.create(name="Bruma Nácar")
        self.source = self.company.sources.create(source=Source.GRAYHATWARFARE, enabled=True)
        self.configured_queries = [
            self.source.queries.create(kind=CompanyQuery.Kind.LITERAL, original_text=text)
            for text in ('  "Contact sheet"  ', '"Guides"', '"Folder"')
        ]

    def start_run(self, *, due_at=None):
        origin = SearchRunOrigin.MANUAL if due_at is None else SearchRunOrigin.SCHEDULED
        run = self.source.search_runs.create(status=SearchRunStatus.RUNNING, origin=origin)
        if due_at is not None:
            cycle = MonitorCycle.objects.create(company=self.company, due_at=due_at)
            MonitorParticipation.objects.create(
                cycle=cycle,
                company_source=self.source,
                search_run=run,
                status=MonitorParticipationStatus.STARTED,
            )
        return run

    def query(self, run, index=0):
        configured = self.configured_queries[index]
        return run.queries.create(
            company_query=configured,
            kind=configured.kind,
            original_text=configured.original_text,
            effective_query=configured.original_text,
            position=0,
        )

    def page(self, query, *references, coverage=PageCoverage.COMPLETE, next_position=None):
        return PageResult(
            request=PageRequest(
                source_id=self.source.source,
                effective_query=query.effective_query,
                position=query.position,
            ),
            coverage=coverage,
            references=references,
            next_position=next_position,
        )

    def finish(self, run, *, coverage=SearchCoverage.COMPLETE):
        run.status = SearchRunStatus.COMPLETED
        run.coverage = coverage
        run.save(update_fields=["status", "coverage"])

    def baseline(self):
        run = self.start_run(due_at=self.baseline_at)
        query = self.query(run)
        persist_page(
            query.pk, self.page(query, self.reference), expected_pages_processed=0,
            observed_at=self.baseline_at,
        )
        self.finish(run)
        event = ResourceChange.objects.get(search_run=run, kind=ChangeKind.BASELINE)
        self.assertIsNone(event.previous_observation_id)
        return event

    def test_concurrent_queries_keep_both_provenances_but_one_new_event(self):
        self.baseline()
        run = self.start_run(due_at=self.next_at)
        visit = replace(
            self.reference,
            name="Visit sheet",
            storage=replace(self.reference.storage, path="Guides/Visits.txt"),
            published_at=self.published_at,
        )
        barrier = Barrier(2, timeout=10)

        def persist_concurrently(query_id, page):
            try:
                barrier.wait()
                return persist_page(
                    query_id, page, expected_pages_processed=0, observed_at=self.next_at,
                )
            finally:
                connections.close_all()

        first = self.query(run)
        second = self.query(run, 1)
        first_page = self.page(first, visit, visit)
        second_page = self.page(second, replace(visit, provider_id="00043"))
        with ThreadPoolExecutor(max_workers=2) as pool:
            first_result = pool.submit(persist_concurrently, first.pk, first_page)
            second_result = pool.submit(persist_concurrently, second.pk, second_page)
            self.assertTrue(first_result.result(timeout=15))
            self.assertTrue(second_result.result(timeout=15))
        self.assertFalse(persist_page(first.pk, first_page, expected_pages_processed=0))

        event = ResourceChange.objects.get(search_run=run)
        self.assertEqual(event.kind, ChangeKind.NEW)
        self.assertIsNone(event.previous_observation_id)
        self.assertEqual(event.observation.published_at, self.published_at)
        self.assertEqual(event.resource.first_detected_at, self.next_at)
        self.assertIsNone(event.resource.last_relevant_change_at)
        self.assertCountEqual(
            event.resource.observations.values_list(
                "search_run_query__effective_query", "provenance__provider_id"
            ),
            [(first.effective_query, "00042"), (second.effective_query, "00043")],
        )

    def test_equivalent_relevant_changes_share_an_event_but_distinct_changes_do_not(self):
        baseline = self.baseline()
        run = self.start_run(due_at=self.next_at)
        changed = replace(
            self.reference, size_bytes=120,
            modified_at=self.reference.modified_at + timedelta(days=1, microseconds=1),
        )
        for index, reference in enumerate((
            changed, replace(changed, provider_id="00102"),
            replace(changed, modified_at=changed.modified_at + timedelta(microseconds=1)),
        )):
            query = self.query(run, index)
            self.assertTrue(persist_page(
                query.pk, self.page(query, reference), expected_pages_processed=0,
                observed_at=self.next_at + timedelta(minutes=index),
            ))
        events = ResourceChange.objects.filter(search_run=run)
        self.assertCountEqual(
            events.values_list("kind", "previous_observation_id", "observation__modified_at"),
            [
                (ChangeKind.RELEVANT_CHANGE, baseline.observation_id, changed.modified_at),
                (
                    ChangeKind.RELEVANT_CHANGE, baseline.observation_id,
                    changed.modified_at + timedelta(microseconds=1),
                ),
            ],
        )
        self.assertEqual(
            baseline.resource.observations.filter(search_run_query__search_run=run).count(), 3
        )
        baseline.resource.refresh_from_db()
        self.assertEqual(baseline.resource.last_relevant_change_at, self.next_at + timedelta(minutes=2))

    def test_repeat_and_insufficient_evidence_advance_last_seen_but_not_last_change(self):
        baseline = self.baseline()
        resource = baseline.resource
        changed = replace(
            self.reference, size_bytes=120,
            modified_at=self.reference.modified_at + timedelta(days=1),
        )
        cases = (
            (changed, ChangeKind.RELEVANT_CHANGE, ["size_bytes", "modified_at"]),
            (changed, ChangeKind.REPEAT, []),
            (replace(changed, size_bytes=125), ChangeKind.INSUFFICIENT_EVIDENCE, ["size_bytes"]),
        )
        previous = baseline.observation
        for index, (reference, kind, fields) in enumerate(cases):
            with self.subTest(kind=kind):
                observed_at = self.next_at + timedelta(days=index)
                run = self.start_run(due_at=observed_at)
                query = self.query(run)
                persist_page(
                    query.pk, self.page(query, reference), expected_pages_processed=0,
                    observed_at=observed_at,
                )
                self.finish(run)
                event = ResourceChange.objects.get(search_run=run)
                self.assertEqual((event.kind, event.differing_fields), (kind, fields))
                self.assertEqual(event.previous_observation_id, previous.pk)
                resource.refresh_from_db()
                self.assertEqual(resource.last_observed_at, observed_at)
                self.assertEqual(resource.last_relevant_change_at, self.next_at)
                previous = event.observation

    def test_stage_three_observation_is_prior_evidence_with_unknown_dates_intact(self):
        historical_run = self.start_run()
        historical_query = self.query(historical_run)
        resource = Resource.objects.create(
            company_source=self.source,
            storage_type=self.reference.storage.storage_type,
            bucket=self.reference.storage.bucket,
            path=self.reference.storage.path,
            first_detected_at=self.baseline_at,
            last_observed_at=self.baseline_at,
        )
        reference = replace(self.reference, modified_at=None)
        historical = Observation.objects.create(
            resource=resource, search_run_query=historical_query, observed_at=self.baseline_at,
            name=reference.name, size_bytes=reference.size_bytes,
            attribution_evidence=list(reference.attribution_evidence),
        )
        original_provenance = Provenance.objects.create(
            observation=historical, url=reference.url, provider_id=reference.provider_id,
            provider_bucket_id=reference.provider_bucket_id,
        )
        self.finish(historical_run)
        run = self.start_run(due_at=self.next_at)
        query = self.query(run)
        persist_page(
            query.pk, self.page(query, reference), expected_pages_processed=0,
            observed_at=self.next_at,
        )
        event = ResourceChange.objects.get()
        self.assertEqual(event.kind, ChangeKind.REPEAT)
        self.assertEqual(event.previous_observation_id, historical.pk)
        self.assertEqual(event.previous_observation.provenance, original_provenance)
        for observation in (event.previous_observation, event.observation):
            self.assertEqual(observation.name, reference.name)
            self.assertIsNone(observation.published_at)
            self.assertIsNone(observation.modified_at)
            self.assertIsNone(observation.captured_at)
        self.assertEqual(event.resource.first_detected_at, self.baseline_at)
        self.assertIsNone(event.resource.last_relevant_change_at)

    def test_completed_empty_run_establishes_a_baseline(self):
        initial = self.start_run(due_at=self.baseline_at)
        initial_query = self.query(initial)
        persist_page(
            initial_query.pk, self.page(initial_query, coverage=PageCoverage.EMPTY),
            expected_pages_processed=0, observed_at=self.baseline_at,
        )
        self.finish(initial, coverage=SearchCoverage.EMPTY)
        run = self.start_run(due_at=self.next_at)
        query = self.query(run)
        persist_page(
            query.pk, self.page(query, self.reference), expected_pages_processed=0,
            observed_at=self.next_at,
        )
        self.assertEqual(ResourceChange.objects.get(search_run=run).kind, ChangeKind.NEW)

    def test_history_and_last_change_roll_back_with_cursor_and_commit_once_on_retry(self):
        baseline = self.baseline()
        run = self.start_run(due_at=self.next_at)
        query = self.query(run)
        updated = replace(
            self.reference, size_bytes=120, modified_at=self.reference.modified_at + timedelta(days=1)
        )
        page = self.page(query, updated, coverage=PageCoverage.PARTIAL, next_position=1)
        observer = psycopg.connect(**connection.get_connection_params(), autocommit=True)
        self.addCleanup(observer.close)

        def committed_state():
            return observer.execute(
                "SELECT q.position::text, q.pages_processed, r.last_relevant_change_at, "
                "(SELECT count(*) FROM inventory_resourcechange WHERE search_run_id = q.search_run_id), "
                "(SELECT count(*) FROM inventory_observation WHERE search_run_query_id = q.id), "
                "(SELECT count(*) FROM inventory_provenance p JOIN inventory_observation o "
                "ON p.observation_id = o.id WHERE o.search_run_query_id = q.id) "
                "FROM inventory_searchrunquery q CROSS JOIN inventory_resource r "
                "WHERE q.id = %s AND r.id = %s",
                [query.pk, baseline.resource_id],
            ).fetchone()

        before = ("0", 0, None, 0, 0, 0)
        save = SearchRunQuery.save

        def fail_after_writes(saved_query, **kwargs):
            save(saved_query, **kwargs)
            self.assertEqual(saved_query.position, 1)
            event = ResourceChange.objects.get(search_run=run)
            self.assertEqual(event.resource.last_relevant_change_at, self.next_at)
            self.assertEqual(event.observation.provenance.provider_id, "00042")
            self.assertEqual(committed_state(), before)
            raise RuntimeError("Forced error after checkpoint write")

        with patch.object(SearchRunQuery, "save", autospec=True, side_effect=fail_after_writes):
            with self.assertRaisesRegex(RuntimeError, "Forced error after checkpoint write"):
                persist_page(query.pk, page, expected_pages_processed=0, observed_at=self.next_at)

        self.assertEqual(committed_state(), before)
        self.assertTrue(persist_page(query.pk, page, expected_pages_processed=0, observed_at=self.next_at))
        self.assertFalse(persist_page(query.pk, page, expected_pages_processed=0, observed_at=self.next_at))
        self.assertEqual(committed_state(), ("1", 1, self.next_at, 1, 1, 1))
