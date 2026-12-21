"""Private notification destinations. Never accept a URL or a request host."""

from django.urls import reverse

from .config import private_origin


def internal_id(value):
    """Only positive PostgreSQL bigint keys can appear in messages or paths."""
    if type(value) is not int or not 0 < value < 2**63:
        raise ValueError("A valid internal identifier is required.")
    return value


def assessment_link(*, company_id, resource_id, assessment_id):
    return private_origin() + reverse("inbox:assessment_detail", kwargs={
        "pk": internal_id(company_id),
        "resource_pk": internal_id(resource_id),
        "assessment_pk": internal_id(assessment_id),
    })


def inbox_link(company_id):
    return private_origin() + reverse("inbox:list", kwargs={"pk": internal_id(company_id)})


def directory_link():
    # Budget views are company-scoped, but exhaustion belongs to the installation.
    return private_origin() + reverse("companies:list")
