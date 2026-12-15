from datetime import UTC, datetime, timedelta

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.test import TestCase

from companies.models import Company, CompanyQuery, Source

from .models import AttributionConfidence, Observation, Provenance, Resource, SearchRun


class InventoryModelTests(TestCase):
    first_detection = datetime(2026, 11, 28, 10, tzinfo=UTC)
    last_observation = first_detection + timedelta(days=1)
    storage = {"storage_type": "aws", "bucket": "inventario-ejemplo", "path": "Guías/Ficha.txt"}

    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="Bruma Nácar")
        cls.company_source = cls.company.sources.create(source=Source.GRAYHATWARFARE)
        cls.search_run = SearchRun.objects.create(company_source=cls.company_source)
        cls.query = cls.create_run_query(
            cls.search_run,
            ' "{empresa}" "Ficha" ',
            ' "Bruma Nácar" "Ficha" ',
            CompanyQuery.Kind.TEMPLATE,
        )
        cls.resource = cls.create_resource(cls.company_source)

    @staticmethod
    def create_run_query(run, original_text, effective_query, kind=CompanyQuery.Kind.LITERAL):
        query = run.company_source.queries.create(kind=kind, original_text=original_text)
        return run.queries.create(
            company_query=query,
            kind=kind,
            original_text=original_text,
            effective_query=effective_query,
        )

    @classmethod
    def create_resource(cls, company_source, **storage):
        return company_source.resources.create(
            first_detected_at=cls.first_detection,
            last_observed_at=cls.last_observation,
            **(cls.storage | storage),
        )

    def test_two_queries_retain_two_provenances_for_one_resource(self):
        second_query = self.create_run_query(self.search_run, '"guía pública"', '"guía pública"')
        for query, time, file_id, bucket_id in (
            (self.query, self.first_detection, "00017", "002"),
            (second_query, self.last_observation, "index-94", "index-9"),
        ):
            observation = self.resource.observations.create(
                search_run_query=query, observed_at=time, name="Ficha.txt"
            )
            Provenance.objects.create(
                observation=observation, provider_id=file_id, provider_bucket_id=bucket_id
            )

        self.assertEqual(Resource.objects.count(), 1)
        self.assertEqual(
            list(
                Provenance.objects.filter(observation__resource=self.resource)
                .order_by("observation__observed_at")
                .values_list(
                    "observation__search_run_query__search_run__company_source__source",
                    "observation__search_run_query__original_text",
                    "observation__search_run_query__effective_query",
                    "provider_id",
                    "provider_bucket_id",
                )
            ),
            [
                (
                    Source.GRAYHATWARFARE,
                    ' "{empresa}" "Ficha" ',
                    ' "Bruma Nácar" "Ficha" ',
                    "00017",
                    "002",
                ),
                (Source.GRAYHATWARFARE, '"guía pública"', '"guía pública"', "index-94", "index-9"),
            ],
        )

    def test_the_same_location_keeps_separate_investigation_contexts(self):
        other_company = Company.objects.create(name="Orla Junco")
        other_source = other_company.sources.create(source=Source.GRAYHATWARFARE)
        other_resource = self.create_resource(other_source)
        other_run = SearchRun.objects.create(company_source=other_source)
        other_query = self.create_run_query(other_run, '"Orla Junco"', '"Orla Junco"')

        self.assertEqual(Resource.objects.count(), 2)
        self.assertNotEqual(self.resource.pk, other_resource.pk)
        for resource, company, query, confidence, evidence in (
            (
                self.resource,
                self.company,
                self.query,
                AttributionConfidence.CONFIRMED,
                ["Links Bruma Nácar."],
            ),
            (
                other_resource,
                other_company,
                other_query,
                AttributionConfidence.UNCONFIRMED,
                ["Name match only."],
            ),
        ):
            with self.subTest(company=company.name):
                observation = resource.observations.create(
                    search_run_query=query,
                    observed_at=self.first_detection,
                    name="Ficha.txt",
                    publisher="taller-brisa",
                    attribution_confidence=confidence,
                    attribution_evidence=evidence,
                )
                Provenance.objects.create(observation=observation, provider_id="00017")

                saved = resource.observations.select_related("provenance").get()
                self.assertEqual(saved.search_run_query_id, query.pk)
                self.assertEqual(saved.search_run_query.search_run.company_source.company, company)
                self.assertEqual(saved.publisher, "taller-brisa")
                self.assertEqual(saved.attribution_confidence, confidence)
                self.assertEqual(saved.attribution_evidence, evidence)
                self.assertEqual(saved.provenance.provider_id, "00017")

        mismatched_observation = Observation(
            resource=self.resource,
            search_run_query=other_query,
            observed_at=self.first_detection,
            name="Ficha.txt",
        )
        with self.assertRaises(ValidationError) as error:
            mismatched_observation.full_clean()
        self.assertIn("search_run_query", error.exception.message_dict)

    def test_reported_modification_does_not_fill_in_unknown_publication(self):
        modified_at = self.first_detection - timedelta(days=20)
        observation = self.resource.observations.create(
            search_run_query=self.query,
            observed_at=self.last_observation,
            name="Ficha.txt",
            size_bytes=42,
            modified_at=modified_at,
        )

        saved = Observation.objects.select_related("resource").get(pk=observation.pk)
        self.assertIsNone(saved.published_at)
        self.assertIsNone(saved.captured_at)
        self.assertIsNone(saved.publisher)
        self.assertEqual(saved.attribution_confidence, AttributionConfidence.UNCONFIRMED)
        self.assertEqual(saved.size_bytes, 42)
        self.assertEqual(saved.modified_at, modified_at)
        self.assertEqual(saved.observed_at, self.last_observation)
        self.assertEqual(saved.resource.first_detected_at, self.first_detection)
        self.assertEqual(saved.resource.last_observed_at, self.last_observation)

    def test_storage_type_bucket_and_exact_path_distinguish_resources(self):
        for variant in (
            {"storage_type": "azure"},
            {"bucket": "otro-ejemplo"},
            {"path": "Guías/ficha.txt"},
            {"path": "Guías/%46icha.txt"},
            {"path": "Guías/Ficha.txt "},
            {"path": "Gui\u0301as/Ficha.txt"},
        ):
            with self.subTest(variant=variant):
                resource = self.create_resource(self.company_source, **variant)
                resource.refresh_from_db()
                for field, value in (self.storage | variant).items():
                    self.assertEqual(getattr(resource, field), value)

        other_source = self.company.sources.create(source=Source.URLSCAN)
        self.create_resource(other_source)
        with self.assertRaises(IntegrityError) as error, transaction.atomic():
            self.create_resource(self.company_source)
        self.assertEqual(
            error.exception.__cause__.diag.constraint_name, "unique_storage_resource_per_company_source"
        )

    def test_long_exact_path_can_be_indexed_and_deduplicated(self):
        path = "Guías/" + "".join(chr(codepoint) for codepoint in range(0x4E00, 0x5200))
        resource = self.create_resource(self.company_source, path=path)
        resource.refresh_from_db()
        self.assertEqual(resource.path, path)
        with self.assertRaises(IntegrityError) as error, transaction.atomic():
            self.create_resource(self.company_source, path=path)
        self.assertEqual(
            error.exception.__cause__.diag.constraint_name, "unique_storage_resource_per_company_source"
        )

    def test_observation_and_provenance_are_unique_for_a_resource_in_a_run_query(self):
        observation_fields = {
            "search_run_query": self.query,
            "observed_at": self.first_detection,
            "name": "Ficha.txt",
        }
        observation = self.resource.observations.create(**observation_fields)
        Provenance.objects.create(observation=observation, provider_id="00017")

        with self.assertRaises(IntegrityError) as error, transaction.atomic():
            self.resource.observations.create(**observation_fields)
        self.assertEqual(
            error.exception.__cause__.diag.constraint_name, "unique_resource_per_run_query"
        )

        with self.assertRaises(IntegrityError), transaction.atomic():
            Provenance.objects.create(observation=observation, provider_id="index-94")

    def test_relations_protect_existing_inventory_history(self):
        observation = self.resource.observations.create(
            search_run_query=self.query, observed_at=self.first_detection, name="Ficha.txt"
        )
        provenance = Provenance.objects.create(observation=observation)

        for parent, dependent in (
            (self.company_source, self.resource),
            (self.resource, observation),
            (self.query, observation),
            (observation, provenance),
        ):
            with self.subTest(parent=type(parent).__name__):
                with self.assertRaises(ProtectedError) as error:
                    parent.delete()
                self.assertIn(dependent, error.exception.protected_objects)
