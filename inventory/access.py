"""Authorize one metadata request for the configured sample and credential."""

import json
import re
from dataclasses import dataclass, field
from hashlib import sha256

from cryptography.fernet import InvalidToken
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.views.decorators.debug import sensitive_variables

from companies.credentials import decrypt_credential
from companies.models import CompanyQuery, CompanySourceCredential, Source

from .connectors.contracts import PageReason, PageReasonCode, StorageLocation
from .connectors.grayhatwarfare import valid_bearer_token
from .models import SearchRun, SearchRunQuery


@dataclass(frozen=True, kw_only=True)
class ApprovedScope:
    company_id: int
    company_query_id: int
    credential_sha256: str
    effective_query: str
    bucket_filter: str
    storage_type: str
    bucket: str
    path: str
    page_limit: int
    max_offset: int
    max_requests: int

    @classmethod
    def from_settings(cls) -> "ApprovedScope | None":
        try:
            scope = cls(**json.loads(settings.INVENTORY_APPROVED_SCOPE))
        except (ValueError, TypeError, RecursionError):
            return None

        if not all(
            type(value) is int and value > 0
            for value in (scope.company_id, scope.company_query_id, scope.max_requests)
        ):
            return None
        if type(scope.page_limit) is not int or not 1 <= scope.page_limit <= 1000:
            return None
        if type(scope.max_offset) is not int or not 0 <= scope.max_offset < 1_000_000:
            return None
        if not all(
            isinstance(value, str) and value.strip() and "\x00" not in value
            for value in (
                scope.effective_query, scope.bucket_filter, scope.credential_sha256,
                scope.storage_type, scope.bucket, scope.path,
            )
        ):
            return None
        if not re.fullmatch(r"[0-9a-f]{64}", scope.credential_sha256):
            return None
        if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", scope.bucket_filter):
            return None
        # A single filename and a single exact bucket filter keep the query bounded.
        if (
            scope.path.rsplit("/", 1)[-1] != scope.effective_query
            or not re.fullmatch(r"\w[\w.-]*", scope.effective_query)
        ):
            return None
        return scope


@dataclass(frozen=True, kw_only=True)
class ApprovedRead:
    scope: ApprovedScope
    token: str = field(repr=False)

    @property
    def storage(self) -> StorageLocation:
        return StorageLocation(
            storage_type=self.scope.storage_type, bucket=self.scope.bucket, path=self.scope.path
        )


@sensitive_variables()
def authorize_metadata_read(
    run: SearchRun, query: SearchRunQuery, *, using: str
) -> ApprovedRead | PageReason:
    if not settings.INVENTORY_REAL_ENABLED:
        return PageReason(
            code=PageReasonCode.ACCESS_DENIED, detail="Inventory page reading is disabled."
        )

    scope = ApprovedScope.from_settings()
    if scope is None:
        return PageReason(
            code=PageReasonCode.ACCESS_DENIED, detail="No valid metadata scope is configured."
        )

    source = run.company_source
    if (
        not source.enabled
        or source.source != Source.GRAYHATWARFARE
        or source.company_id != scope.company_id
    ):
        return PageReason(
            code=PageReasonCode.ACCESS_DENIED,
            detail="This company source is outside the approved scope.",
        )

    if (
        query.company_query_id != scope.company_query_id
        or query.effective_query != scope.effective_query
        or not CompanyQuery.objects.using(using).filter(
            pk=query.company_query_id, company_source=source, enabled=True,
            kind=query.kind, original_text=query.original_text,
        ).exists()
    ):
        return PageReason(
            code=PageReasonCode.FILTER_RESTRICTION, detail="This query is outside the approved scope."
        )

    if type(query.position) is not int or not 0 <= query.position <= scope.max_offset:
        return PageReason(
            code=PageReasonCode.FILTER_RESTRICTION, detail="This offset is outside the approved scope."
        )

    if run.request_count >= scope.max_requests:
        return PageReason(
            code=PageReasonCode.QUOTA_EXHAUSTED,
            detail="The approved per-run request limit was reached.",
        )

    ciphertext = CompanySourceCredential.objects.using(using).filter(
        company_source=source,
    ).values_list("ciphertext", flat=True).first()
    if not ciphertext or sha256(ciphertext).hexdigest() != scope.credential_sha256:
        return _credential_denied()

    try:
        token = decrypt_credential(ciphertext)
    except (ImproperlyConfigured, InvalidToken, UnicodeDecodeError):
        return _credential_denied()
    if not valid_bearer_token(token):
        return _credential_denied()
    return ApprovedRead(scope=scope, token=token)


def _credential_denied() -> PageReason:
    return PageReason(
        code=PageReasonCode.ACCESS_DENIED,
        detail="The approved company source credential is unavailable.",
    )
