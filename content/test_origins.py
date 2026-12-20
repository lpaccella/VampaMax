from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from companies.models import Company

from .models import ServerReview
from .origins import resolve_origin


class OriginTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.bruma = Company.objects.create(name="Bruma Nácar")
        cls.orla = Company.objects.create(name="Orla Junco")

    def resolve(self, url, company=None):
        return resolve_origin(company=company or self.bruma, url=url)

    def test_exact_server_requires_company_specific_evidence(self):
        host = "docs.bruma.example"
        self.bruma.domains.create(hostname=host)
        url = f"https://{host}/guide"
        self.assertEqual(self.resolve(url).classification, "uncertain")
        ServerReview.objects.create(
            company=self.bruma, hostname=host.upper(), evidence="Owner record BR-01",
            classification="confirmed_own", reviewed_at=timezone.now(),
        )
        self.assertEqual(self.resolve(url).classification, "confirmed_own")
        self.assertEqual(self.resolve(url, self.orla).classification, "uncertain")
        self.assertEqual(self.resolve(f"https://alt.{host}/guide").classification, "uncertain")

    def test_alias_needs_its_own_dated_review(self):
        target = "docs.bruma.example"
        ServerReview.objects.create(
            company=self.bruma, hostname=target, classification="confirmed_own",
            evidence="Owner record BR-02", reviewed_at=timezone.now(),
        )
        alias = ServerReview.objects.create(
            company=self.bruma, hostname="alias.bruma.example", alias_target=target
        )
        url = f"https://{alias.hostname}/guide"
        self.assertEqual(self.resolve(url).classification, "uncertain")
        alias.classification = "confirmed_own"
        alias.reviewed_at = timezone.now()
        with self.assertRaises(ValidationError):
            alias.save()
        alias.evidence = "Owner validated alias and destination in BR-03"
        alias.save()
        self.assertEqual(self.resolve(url).classification, "confirmed_own")
        self.assertNotEqual(self.resolve(url).identity, self.resolve(f"https://{target}").identity)

        alias.alias_target = "other.bruma.example"
        with self.assertRaises(ValidationError):
            alias.save()
        alias.refresh_from_db()
        self.assertEqual(alias.alias_target, target)

    def test_repository_identity_separates_units_authorities_and_companies(self):
        url = "https://github.com/taller/fichas/blob/main/guide.pdf"
        origin = self.resolve(url)
        self.assertEqual(origin.classification, "third_party")
        self.assertTrue(origin.allows_standing_permission)
        self.assertEqual(origin.identity.unit, "taller/fichas")
        self.assertEqual(origin.identity, self.resolve(
            "https://GITHUB.COM:443/Taller/Fichas/blob/main/other.pdf"
        ).identity)
        for replacement in ("https://github.com/taller/other/blob/main/guide.pdf",
                            url.replace("https:", "http:"), url.replace(".com/", ".com:8443/")):
            self.assertNotEqual(origin.identity, self.resolve(replacement).identity)
        self.assertNotEqual(origin.identity, self.resolve(url, self.orla).identity)

    def test_shared_bucket_repository_and_workspace_boundaries(self):
        for url, other, kind in (
            ("https://s3.amazonaws.com/alpha/file", "https://s3.amazonaws.com/beta/file", "bucket"),
            ("https://alpha.s3.amazonaws.com/file", "https://beta.s3.amazonaws.com/file", "bucket"),
            ("https://gitlab.com/team/group/one/-/blob/main/a",
             "https://gitlab.com/team/group/two/-/blob/main/a", "repository"),
            ("https://api.getpostman.com/workspaces/00000000-0000-4000-8000-000000000001",
             "https://api.getpostman.com/workspaces/00000000-0000-4000-8000-000000000002",
             "workspace"),
        ):
            with self.subTest(kind=kind, url=url):
                self.assertEqual(self.resolve(url).identity.unit_kind, kind)
                self.assertNotEqual(self.resolve(url).identity, self.resolve(other).identity)

    def test_ambiguous_shared_urls_remain_exact_even_with_a_host_review(self):
        ServerReview.objects.create(
            company=self.bruma, hostname="github.com", classification="confirmed_own",
            evidence="Fictional host record", reviewed_at=timezone.now(),
        )
        for path in ("/orgs/taller", "/taller", "/taller/fichas/blob/../other", "/taller/fichas%2Fother"):
            url = f"https://github.com{path}"
            with self.subTest(path=path):
                origin = self.resolve(url)
                self.assertEqual(origin.classification, "uncertain")
                self.assertFalse(origin.allows_standing_permission)
                self.assertNotEqual(origin.identity, self.resolve(url + "?version=2").identity)

    def test_manually_identified_external_server(self):
        ServerReview.objects.create(
            company=self.bruma, hostname="publisher.example", classification="third_party",
            evidence="Publisher record EX-01", reviewed_at=timezone.now(),
        )
        origin = self.resolve("https://publisher.example/guide")
        self.assertEqual(origin.classification, "third_party")
        self.assertEqual(origin.identity.unit_kind, "server")

    def test_missing_and_invalid_destinations(self):
        for url in (None, "/relative", "https://owner@bruma.example/path", "https://x.example:bad"):
            with self.subTest(url=url), self.assertRaises(ValidationError):
                self.resolve(url)
