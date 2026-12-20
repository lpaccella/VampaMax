from datetime import timedelta

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from companies.models import Company, CompanyQuery, Source
from inventory.models import Provenance, SearchRun

from .models import ContentRequest, create_content_request


def inventory_sample(name, urls):
    company = Company.objects.create(name=name)
    source = company.sources.create(source=Source.GRAYHATWARFARE)
    now = timezone.now()
    resource = source.resources.create(
        storage_type="aws", bucket="fictional", path="guide.pdf",
        first_detected_at=now, last_observed_at=now,
    )
    run = SearchRun.objects.create(company_source=source)
    provenances = []
    for index, url in enumerate(urls):
        text = f"guide {index}"
        query = source.queries.create(kind=CompanyQuery.Kind.LITERAL, original_text=text)
        run_query = run.queries.create(
            company_query=query, kind=query.kind, original_text=text, effective_query=text
        )
        observation = resource.observations.create(
            search_run_query=run_query, observed_at=now, name="guide.pdf"
        )
        provenances.append(Provenance.objects.create(observation=observation, url=url))
    return company, resource, provenances


class ContentRequestTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.bruma, cls.resource, cls.provenances = inventory_sample(
            "Bruma Nácar", ["https://first.example/guide", "https://second.example/guide"]
        )
        cls.orla, cls.other_resource, cls.other_provenances = inventory_sample(
            "Orla Junco", ["https://other.example/guide"]
        )

    def test_request_preserves_selected_provenance(self):
        before = timezone.now()
        request = create_content_request(
            company=self.bruma, resource=self.resource, provenance=self.provenances[1],
            reason="Review the guide.",
        )
        request.refresh_from_db()
        self.assertEqual(request.company, self.bruma)
        self.assertEqual(request.resource, self.resource)
        self.assertEqual(request.provenance, self.provenances[1])
        self.assertEqual(request.provenance.url, "https://second.example/guide")
        self.assertEqual(request.reason, "Review the guide.")
        self.assertEqual(request.status, "pending")
        self.assertEqual(request.requested_at.utcoffset(), timedelta(0))
        self.assertLessEqual(before, request.requested_at)
        self.assertLessEqual(request.requested_at, timezone.now())

    def test_mixed_relationships_leave_no_requests(self):
        for company, resource, provenance in (
            (self.orla, self.resource, self.provenances[1]),
            (self.bruma, self.other_resource, self.provenances[1]),
            (self.bruma, self.resource, self.other_provenances[0]),
        ):
            with self.subTest(company=company.pk, resource=resource.pk, provenance=provenance.pk):
                with self.assertRaises(ValidationError):
                    create_content_request(
                        company=company, resource=resource, provenance=provenance, reason="Review."
                    )
                self.assertFalse(ContentRequest.objects.exists())

    def test_blank_reason_leaves_no_request(self):
        with self.assertRaises(ValidationError):
            create_content_request(
                company=self.bruma, resource=self.resource, provenance=self.provenances[0],
                reason="   ",
            )
        self.assertFalse(ContentRequest.objects.exists())
