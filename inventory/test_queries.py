from dataclasses import asdict

from django.core.exceptions import ValidationError
from django.test import TestCase

from companies.models import Company, CompanyQuery, Source

from .models import SearchRun
from .queries import PreparedQuery, prepare_queries


LITERAL = '\n  "Bruma Nácar"   "{literal}" "guía pública" \t\r\n'
TEMPLATE = '\n  "{empresa}"  "{dominio}" "guía pública" \t\r\n'
EXPANDED = '\n  "Bruma Nácar"  "bruma-nacar.example" "guía pública" \t\r\n'


class PrepareQueriesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="Bruma Nácar")
        cls.company_source = cls.company.sources.create(source=Source.GRAYHATWARFARE, enabled=True)

    def create_query(self, text, kind=CompanyQuery.Kind.LITERAL):
        return self.company_source.queries.create(kind=kind, original_text=text, enabled=True)

    def prepare(self, *, domain_id=None):
        return prepare_queries(self.company, Source.GRAYHATWARFARE, domain_id=domain_id)

    def test_literal_text_is_copied_verbatim(self):
        query = self.create_query(LITERAL)

        self.assertEqual(
            self.prepare(),
            (
                PreparedQuery(
                    company_query_id=query.pk,
                    kind=CompanyQuery.Kind.LITERAL,
                    original_text=LITERAL,
                    effective_query=LITERAL,
                ),
            ),
        )

    def test_template_expands_exactly_with_the_only_domain(self):
        self.company.domains.create(hostname="bruma-nacar.example")
        query = self.create_query(TEMPLATE, CompanyQuery.Kind.TEMPLATE)

        self.assertEqual(
            self.prepare(),
            (
                PreparedQuery(
                    company_query_id=query.pk,
                    kind=CompanyQuery.Kind.TEMPLATE,
                    original_text=TEMPLATE,
                    effective_query=EXPANDED,
                ),
            ),
        )

    def test_company_only_template_needs_no_domain_and_expands_once(self):
        Company.objects.filter(pk=self.company.pk).update(name="Archivo {dominio}")
        self.create_query('"{empresa}"  "{empresa}"', CompanyQuery.Kind.TEMPLATE)

        self.assertEqual(self.prepare()[0].effective_query, '"Archivo {dominio}"  "Archivo {dominio}"')

    def test_unknown_variables_are_rejected(self):
        query = self.create_query("{dominio} {pais}", CompanyQuery.Kind.TEMPLATE)

        with self.assertRaisesMessage(ValidationError, str(query.pk)) as error:
            self.prepare()

        self.assertEqual(error.exception.code, "unknown_variable")
        self.assertIn("{pais}", error.exception.messages[0])

    def test_malformed_braces_are_rejected(self):
        self.create_query('"{empresa"', CompanyQuery.Kind.TEMPLATE)

        with self.assertRaisesMessage(ValidationError, "unmatched or nested brace") as error:
            self.prepare()

        self.assertEqual(error.exception.code, "invalid_template")

    def test_missing_domain_is_rejected_when_the_template_needs_it(self):
        self.create_query(TEMPLATE, CompanyQuery.Kind.TEMPLATE)

        with self.assertRaisesMessage(ValidationError, "Add a domain") as error:
            self.prepare()

        self.assertEqual(error.exception.code, "missing_domain")

    def test_ambiguous_domain_requires_an_explicit_choice(self):
        self.company.domains.create(hostname="bruma-nacar.example")
        selected = self.company.domains.create(hostname="guias-bruma.example")
        self.create_query(TEMPLATE, CompanyQuery.Kind.TEMPLATE)

        with self.assertRaisesMessage(ValidationError, "Select one of this company's domains") as error:
            self.prepare()

        self.assertEqual(error.exception.code, "ambiguous_domain")
        self.assertEqual(
            self.prepare(domain_id=selected.pk)[0].effective_query,
            '\n  "Bruma Nácar"  "guias-bruma.example" "guía pública" \t\r\n',
        )

    def test_foreign_domain_is_rejected_even_if_its_hostname_matches(self):
        self.company.domains.create(hostname="bruma-nacar.example")
        other_company = Company.objects.create(name="Orla Junco")
        foreign = other_company.domains.create(hostname="bruma-nacar.example")
        self.create_query(TEMPLATE, CompanyQuery.Kind.TEMPLATE)

        with self.assertRaisesMessage(ValidationError, "belongs to this company") as error:
            self.prepare(domain_id=foreign.pk)

        self.assertEqual(error.exception.code, "invalid_domain")

    def test_only_enabled_queries_of_the_selected_company_source_are_prepared_in_order(self):
        self.company_source.queries.create(
            kind=CompanyQuery.Kind.TEMPLATE, original_text="{ignored}", enabled=False
        )
        other_source = self.company.sources.create(source=Source.GITHUB, enabled=True)
        other_company = Company.objects.create(name="Orla Junco")
        foreign_source = other_company.sources.create(source=Source.GRAYHATWARFARE, enabled=True)
        for source in (other_source, foreign_source):
            source.queries.create(kind=CompanyQuery.Kind.LITERAL, original_text="Excluded", enabled=True)

        self.assertEqual(self.prepare(), ())
        first = self.create_query("First")
        second = self.create_query("Second")

        self.assertEqual([query.company_query_id for query in self.prepare()], [first.pk, second.pk])

    def test_disabled_source_cannot_prepare_enabled_queries(self):
        self.create_query("Stored query")
        self.company.sources.filter(pk=self.company_source.pk).update(enabled=False)

        with self.assertRaisesMessage(ValidationError, "source is not enabled") as error:
            self.prepare()

        self.assertEqual(error.exception.code, "source_disabled")

    def test_prepared_fields_persist_the_text_and_kind_when_configuration_changes(self):
        domain = self.company.domains.create(hostname="bruma-nacar.example")
        query = self.create_query(TEMPLATE, CompanyQuery.Kind.TEMPLATE)
        search_run = SearchRun.objects.create(company_source=self.company_source)
        snapshot = search_run.queries.create(**asdict(self.prepare()[0]))

        Company.objects.filter(pk=self.company.pk).update(name="Bruma Revisada")
        self.company.domains.filter(pk=domain.pk).update(hostname="bruma-revisada.example")
        company_queries = self.company_source.queries.filter(pk=query.pk)
        company_queries.update(kind=CompanyQuery.Kind.LITERAL, original_text="Revised query")

        snapshot.refresh_from_db()
        self.assertEqual(snapshot.company_query_id, query.pk)
        self.assertEqual(snapshot.search_run.company_source_id, self.company_source.pk)
        self.assertEqual(snapshot.kind, CompanyQuery.Kind.TEMPLATE)
        self.assertEqual(snapshot.original_text, TEMPLATE)
        self.assertEqual(snapshot.effective_query, EXPANDED)
        self.assertEqual(self.prepare()[0].effective_query, "Revised query")
