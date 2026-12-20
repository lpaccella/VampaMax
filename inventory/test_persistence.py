from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import psycopg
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
from .models import (
    AttributionConfidence,
    Observation,
    Provenance,
    Resource,
    SearchCoverage,
    SearchRunQuery,
    SearchRunStatus,
)
from .persistence import persist_page


class PagePersistenceTests(TransactionTestCase):
    observed_at = datetime(2026, 11, 30, 10, tzinfo=UTC)
    reference = NormalizedReference(
        name="Ficha.txt",
        storage=StorageLocation(
            storage_type="aws", bucket="inventario-ejemplo", path="Guías/Ficha.txt"
        ),
        url="https://inventario-ejemplo.example/Guías/Ficha.txt",
        provider_id="00017",
        provider_bucket_id="002",
        size_bytes=42,
        modified_at=observed_at - timedelta(days=4),
    )

    def setUp(self):
        clean_created_queue_rows_after_test(self)
        company = Company.objects.create(name="Bruma Nácar")
        company.domains.create(hostname="bruma-nacar.example")
        self.source = company.sources.create(source=Source.GRAYHATWARFARE, enabled=True)
        self.run = self.source.search_runs.create(status=SearchRunStatus.RUNNING)
        self.query = self.create_query('  "Bruma Nácar" "Ficha"  ')

    def create_query(self, text, *, position=0):
        configured = self.source.queries.create(kind=CompanyQuery.Kind.LITERAL, original_text=text)
        return self.run.queries.create(
            company_query=configured,
            kind=configured.kind,
            original_text=configured.original_text,
            effective_query=text,
            position=position,
        )

    def page(self, query, *, coverage=PageCoverage.PARTIAL, next_position=1, **fields):
        return PageResult(
            request=PageRequest(
                source_id=self.source.source,
                effective_query=query.effective_query,
                position=query.position,
            ),
            coverage=coverage,
            next_position=next_position,
            **({"references": (self.reference,)} | fields),
        )

    def test_inventory_and_checkpoint_commit_together_and_roll_back_after_writes(self):
        page = self.page(self.query)
        observer = psycopg.connect(**connection.get_connection_params(), autocommit=True)
        self.addCleanup(observer.close)

        def committed_state():
            return observer.execute(
                "SELECT position::text, pages_processed, reference_count, "
                "(SELECT count(*) FROM inventory_resource), "
                "(SELECT count(*) FROM inventory_observation), "
                "(SELECT count(*) FROM inventory_provenance) "
                "FROM inventory_searchrunquery WHERE id = %s",
                [self.query.pk],
            ).fetchone()

        before = ("0", 0, 0, 0, 0, 0)
        save = SearchRunQuery.save

        def fail_after_save(query, **kwargs):
            save(query, **kwargs)
            self.assertEqual(SearchRunQuery.objects.get(pk=query.pk).position, 1)
            self.assertEqual(Resource.objects.count(), 1)
            self.assertEqual(Observation.objects.count(), 1)
            self.assertEqual(Provenance.objects.count(), 1)
            self.assertEqual(committed_state(), before)
            raise RuntimeError("Forced error after checkpoint write")

        with patch.object(SearchRunQuery, "save", autospec=True, side_effect=fail_after_save):
            with self.assertRaisesRegex(RuntimeError, "Forced error after checkpoint write"):
                persist_page(self.query.pk, page, expected_pages_processed=0)

        self.assertEqual(committed_state(), before)
        self.assertTrue(persist_page(self.query.pk, page, expected_pages_processed=0))
        self.assertEqual(committed_state(), ("1", 1, 1, 1, 1, 1))

    def test_two_queries_keep_two_provenances_and_replay_changes_nothing(self):
        other_query = self.create_query('"guía pública"')
        other_reference = replace(self.reference, provider_id="index-94", provider_bucket_id="index-9")
        first_page = self.page(self.query, references=(self.reference, self.reference))
        other_page = self.page(other_query, references=(other_reference,))

        self.assertTrue(
            persist_page(
                self.query.pk, first_page, expected_pages_processed=0, observed_at=self.observed_at
            )
        )
        self.assertTrue(
            persist_page(
                other_query.pk, other_page, expected_pages_processed=0, observed_at=self.observed_at
            )
        )
        self.assertFalse(
            persist_page(
                self.query.pk,
                first_page,
                expected_pages_processed=0,
                observed_at=self.observed_at + timedelta(hours=1),
            )
        )
        self.assertFalse(persist_page(self.query.pk, first_page, expected_pages_processed=1))

        resource = Resource.objects.get()
        self.assertEqual(resource.path, self.reference.storage.path)
        self.assertEqual(resource.last_observed_at, self.observed_at)
        self.assertEqual(resource.observations.count(), 2)
        self.assertCountEqual(
            Provenance.objects.values_list(
                "observation__search_run_query__effective_query", "provider_id", "provider_bucket_id"
            ),
            [
                (self.query.effective_query, "00017", "002"),
                (other_query.effective_query, "index-94", "index-9"),
            ],
        )
        self.query.refresh_from_db()
        self.assertEqual(self.query.position, 1)
        self.assertEqual(self.query.pages_processed, 1)
        self.assertEqual(self.query.reference_count, 1)

    def test_later_run_updates_last_observation_and_keeps_first_detection(self):
        first_page = self.page(self.query, coverage=PageCoverage.COMPLETE, next_position=None)
        persist_page(
            self.query.pk, first_page, expected_pages_processed=0, observed_at=self.observed_at
        )
        self.run.status = SearchRunStatus.COMPLETED
        self.run.save(update_fields=["status"])
        later_run = self.source.search_runs.create(status=SearchRunStatus.RUNNING)
        later_query = later_run.queries.create(
            company_query=self.query.company_query,
            kind=self.query.kind,
            original_text=self.query.original_text,
            effective_query=self.query.effective_query,
            position=0,
        )
        later_at = self.observed_at + timedelta(days=1)
        self.assertTrue(
            persist_page(
                later_query.pk, first_page, expected_pages_processed=0, observed_at=later_at
            )
        )

        resource = Resource.objects.get()
        self.assertEqual(resource.first_detected_at, self.observed_at)
        self.assertEqual(resource.last_observed_at, later_at)
        self.assertEqual(
            list(resource.observations.order_by("observed_at").values_list("observed_at", flat=True)),
            [self.observed_at, later_at],
        )
        self.assertEqual(Provenance.objects.count(), 2)

    def test_explicit_relationship_preserves_third_party_publisher_and_homonym(self):
        linked = replace(
            self.reference,
            url="https://guias.taller-brisa.example/ficha",
            publisher="taller-brisa",
            attribution_evidence=("Identifies Bruma Nácar and links https://bruma-nacar.example/.",),
        )
        homonym = replace(
            self.reference,
            name="Agenda Bruma Nácar.txt",
            storage=replace(self.reference.storage, path="club/Agenda Bruma Nácar.txt"),
            url="https://club-del-faro.example/agenda",
            publisher="club-del-faro",
            attribution_evidence=("The club uses the same name.",),
        )
        page = self.page(self.query, references=(linked, homonym))
        persist_page(self.query.pk, page, expected_pages_processed=0, confirmed_references={linked})

        for reference, confidence in (
            (linked, AttributionConfidence.CONFIRMED),
            (homonym, AttributionConfidence.UNCONFIRMED),
        ):
            with self.subTest(publisher=reference.publisher):
                saved = Observation.objects.select_related("provenance").get(name=reference.name)
                self.assertEqual(saved.publisher, reference.publisher)
                self.assertEqual(saved.attribution_evidence, list(reference.attribution_evidence))
                self.assertEqual(saved.attribution_confidence, confidence)
                self.assertEqual(saved.provenance.url, reference.url)
                self.assertEqual(saved.size_bytes, reference.size_bytes)
                self.assertEqual(saved.modified_at, reference.modified_at)
                self.assertIsNone(saved.published_at)

    def test_reused_cursor_rejects_an_old_page_even_when_the_position_matches(self):
        query = self.create_query('"Ficha"', position="opaque-a")
        first_page = self.page(query, next_position="opaque-b")
        self.assertTrue(persist_page(query.pk, first_page, expected_pages_processed=0))
        query.refresh_from_db()
        second_page = self.page(query, references=(), next_position="opaque-a")
        self.assertTrue(persist_page(query.pk, second_page, expected_pages_processed=1))
        self.assertFalse(persist_page(query.pk, first_page, expected_pages_processed=0))

        query.refresh_from_db()
        self.assertEqual(query.position, "opaque-a")
        self.assertEqual(query.pages_processed, 2)
        self.assertEqual(query.reference_count, 1)

    def test_empty_terminal_page_cannot_be_applied_again_at_a_null_position(self):
        query = self.create_query('"Nada"', position=None)
        page = self.page(query, coverage=PageCoverage.EMPTY, references=(), next_position=None)
        self.assertTrue(persist_page(query.pk, page, expected_pages_processed=0))
        self.assertFalse(persist_page(query.pk, page, expected_pages_processed=1))

        query.refresh_from_db()
        self.assertIsNone(query.position)
        self.assertEqual(query.pages_processed, 1)
        self.assertEqual(query.coverage, SearchCoverage.EMPTY)

    def test_empty_final_page_keeps_references_from_previous_pages(self):
        persist_page(self.query.pk, self.page(self.query), expected_pages_processed=0)
        self.query.refresh_from_db()
        final_page = self.page(
            self.query, coverage=PageCoverage.EMPTY, references=(), next_position=None
        )
        self.assertTrue(persist_page(self.query.pk, final_page, expected_pages_processed=1))

        self.query.refresh_from_db()
        self.assertIsNone(self.query.position)
        self.assertEqual(self.query.coverage, SearchCoverage.COMPLETE)
        self.assertEqual(self.query.reference_count, 1)
        self.assertEqual(Provenance.objects.count(), 1)

    def test_restricted_page_keeps_references_and_leaves_position_pending(self):
        restricted = self.page(
            self.query,
            coverage=PageCoverage.RESTRICTED,
            next_position=None,
            reason=PageReason(code=PageReasonCode.PLAN_LIMIT, detail="Fixture plan limit."),
        )
        self.assertTrue(persist_page(self.query.pk, restricted, expected_pages_processed=0))
        self.assertFalse(persist_page(self.query.pk, restricted, expected_pages_processed=0))
        self.query.refresh_from_db()
        self.assertEqual(self.query.position, 0)
        self.assertEqual(self.query.coverage, SearchCoverage.RESTRICTED)
        self.assertEqual(self.query.reason_code, PageReasonCode.PLAN_LIMIT.value)
        self.assertEqual(self.query.reason_detail, "Fixture plan limit.")
        self.assertEqual(Provenance.objects.count(), 1)

        self.assertTrue(
            persist_page(self.query.pk, self.page(self.query), expected_pages_processed=1)
        )
        self.query.refresh_from_db()
        self.assertEqual(self.query.position, 1)
        self.assertEqual(self.query.reason_code, "")
        self.assertEqual(self.query.reference_count, 1)
        self.assertEqual(Provenance.objects.count(), 1)

    def test_failed_page_records_reason_without_consuming_the_position(self):
        failed = self.page(
            self.query,
            coverage=PageCoverage.FAILED,
            next_position=None,
            references=(),
            reason=PageReason(code=PageReasonCode.TRANSIENT_ERROR, detail="Fixture HTTP failure."),
        )
        self.assertTrue(persist_page(self.query.pk, failed, expected_pages_processed=0))
        self.assertFalse(persist_page(self.query.pk, failed, expected_pages_processed=0))
        self.query.refresh_from_db()
        self.assertEqual(self.query.position, 0)
        self.assertEqual(self.query.coverage, SearchCoverage.FAILED)
        self.assertEqual(self.query.reason_code, PageReasonCode.TRANSIENT_ERROR.value)
        self.assertEqual(self.query.pages_processed, 0)
        self.assertFalse(Resource.objects.exists())

        self.assertTrue(
            persist_page(self.query.pk, self.page(self.query), expected_pages_processed=0)
        )

    def test_page_source_and_literal_effective_text_must_match(self):
        page = self.page(self.query)
        for request in (
            replace(page.request, source_id=Source.GITHUB),
            replace(page.request, effective_query=self.query.effective_query.strip()),
        ):
            with self.subTest(request=request):
                with self.assertRaisesRegex(ValueError, "must match the run query"):
                    persist_page(
                        self.query.pk, replace(page, request=request), expected_pages_processed=0
                    )

        self.assertFalse(Resource.objects.exists())
        self.query.refresh_from_db()
        self.assertEqual(self.query.position, 0)
        self.assertEqual(self.query.pages_processed, 0)
