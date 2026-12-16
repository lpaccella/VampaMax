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
from .models import SearchRun, SearchRunOrigin, SearchRunQuery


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
    account_alias: str | None = None

    @classmethod
    def from_settings(cls) -> tuple["ApprovedScope", ...]:
        try:
            raw = json.loads(settings.INVENTORY_APPROVED_SCOPE)
            entries = raw if isinstance(raw, list) else [raw]
            scopes = tuple(cls(**entry) for entry in entries)
        except (ValueError, TypeError, RecursionError):
            return ()

        keys = {(scope.company_id, scope.company_query_id) for scope in scopes if scope.is_valid()}
        if len(keys) != len(scopes) or (
            isinstance(raw, list) and any(scope.account_alias is None for scope in scopes)
        ):
            return ()
        return scopes

    def is_valid(self) -> bool:
        if not all(
            type(value) is int and value > 0
            for value in (self.company_id, self.company_query_id, self.max_requests)
        ):
            return False
        if self.max_requests > 2_147_483_647:
            return False
        if self.account_alias is not None and (
            not isinstance(self.account_alias, str)
            or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", self.account_alias)
        ):
            return False
        if type(self.page_limit) is not int or not 1 <= self.page_limit <= 1000:
            return False
        if type(self.max_offset) is not int or not 0 <= self.max_offset < 1_000_000:
            return False
        if not all(
            isinstance(value, str) and value.strip() and "\x00" not in value
            for value in (
                self.effective_query, self.bucket_filter, self.credential_sha256,
                self.storage_type, self.bucket, self.path,
            )
        ):
            return False
        if not re.fullmatch(r"[0-9a-f]{64}", self.credential_sha256):
            return False
        if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", self.bucket_filter):
            return False
        # A single filename and a single exact bucket filter keep the query bounded.
        return self.path.rsplit("/", 1)[-1] == self.effective_query and bool(
            re.fullmatch(r"\w[\w.-]*", self.effective_query)
        )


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

    scopes = ApprovedScope.from_settings()
    if not scopes:
        return PageReason(
            code=PageReasonCode.ACCESS_DENIED, detail="No valid metadata scope is configured."
        )

    source = run.company_source
    company_scopes = tuple(scope for scope in scopes if scope.company_id == source.company_id)
    if not source.enabled or source.source != Source.GRAYHATWARFARE or not company_scopes:
        return PageReason(
            code=PageReasonCode.ACCESS_DENIED,
            detail="This company source is outside the approved scope.",
        )

    scope = next(
        (scope for scope in company_scopes if scope.company_query_id == query.company_query_id),
        None,
    )
    if (
        scope is None
        or query.effective_query != scope.effective_query
        or not CompanyQuery.objects.using(using).filter(
            pk=query.company_query_id, company_source=source, enabled=True,
            kind=query.kind, original_text=query.original_text,
        ).exists()
    ):
        return PageReason(
            code=PageReasonCode.FILTER_RESTRICTION, detail="This query is outside the approved scope."
        )
    if scope.account_alias is None and run.origin == SearchRunOrigin.SCHEDULED:
        return PageReason(
            code=PageReasonCode.ACCESS_DENIED, detail="Scheduled reads require an approved account.",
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
