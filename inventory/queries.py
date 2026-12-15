"""Prepare the query text and configuration references copied into a search run."""

import re
from dataclasses import dataclass

from django.core.exceptions import ValidationError

from companies.models import Company, CompanyQuery, Domain


_TEMPLATE_TOKEN = re.compile(r"\{[^{}]*\}|[{}]")
_TEMPLATE_VARIABLES = {"{empresa}", "{dominio}"}


@dataclass(frozen=True, kw_only=True)
class PreparedQuery:
    company_query_id: int
    kind: str
    original_text: str
    effective_query: str


def prepare_queries(
    company: Company, source_id: str, *, domain_id: int | None = None
) -> tuple[PreparedQuery, ...]:
    """Return enabled queries in configuration order for the company's enabled source."""
    company_source = (
        company.sources.filter(source=source_id, enabled=True).select_related("company").first()
    )
    if company_source is None:
        raise ValidationError("This source is not enabled for the company.", code="source_disabled")

    company = company_source.company
    substitutions = {"{empresa}": company.name}
    if domain_id is not None:
        substitutions["{dominio}"] = _domain_hostname(company, domain_id)

    prepared = []
    for query in company_source.queries.filter(enabled=True).order_by("pk"):
        effective_query = query.original_text
        if query.kind == CompanyQuery.Kind.TEMPLATE:
            tokens = set(_TEMPLATE_TOKEN.findall(query.original_text))
            if tokens.intersection(("{", "}")):
                raise ValidationError(
                    "Query %(query_id)s contains an unmatched or nested brace.",
                    code="invalid_template",
                    params={"query_id": query.pk},
                )
            unknown = tokens - _TEMPLATE_VARIABLES
            if unknown:
                raise ValidationError(
                    "Query %(query_id)s uses the unknown template variable %(variable)s.",
                    code="unknown_variable",
                    params={"query_id": query.pk, "variable": min(unknown)},
                )
            if "{dominio}" in tokens and "{dominio}" not in substitutions:
                substitutions["{dominio}"] = _domain_hostname(company, None)
            effective_query = _TEMPLATE_TOKEN.sub(
                lambda match: substitutions[match[0]], query.original_text
            )
        elif query.kind != CompanyQuery.Kind.LITERAL:
            raise ValidationError(
                "Query %(query_id)s has an unsupported query type.",
                code="invalid_query_kind",
                params={"query_id": query.pk},
            )

        prepared.append(
            PreparedQuery(
                company_query_id=query.pk,
                kind=query.kind,
                original_text=query.original_text,
                effective_query=effective_query,
            )
        )

    return tuple(prepared)


def _domain_hostname(company: Company, domain_id: int | None) -> str:
    hostnames = company.domains.values_list("hostname", flat=True)
    if domain_id is not None:
        try:
            return hostnames.get(pk=domain_id)
        except Domain.DoesNotExist as error:
            raise ValidationError(
                "Select a domain that belongs to this company.", code="invalid_domain"
            ) from error

    candidates = list(hostnames.order_by("pk")[:2])
    if not candidates:
        raise ValidationError(
            "The query template requires a domain. Add a domain to this company.",
            code="missing_domain",
        )
    if len(candidates) > 1:
        raise ValidationError(
            "The query template requires a domain. Select one of this company's domains.",
            code="ambiguous_domain",
        )
    return candidates[0]
