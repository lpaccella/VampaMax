"""Read and normalize one page from the GrayHatWarfare Buckets metadata index."""

import re
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from math import ceil

import httpx
from django.views.decorators.debug import sensitive_variables

from companies.models import Source

from .contracts import (
    NormalizedReference,
    PageCoverage,
    PageReason,
    PageReasonCode,
    PageRequest,
    PageResult,
    StorageLocation,
)


_FILES_ENDPOINT = "https://buckets.grayhatwarfare.com/api/v2/files"
_TIMEOUT = httpx.Timeout(10.0)
_OFFSET_LIMIT = 1_000_000
_PLAN_LIMIT_NOTICE = re.compile(
    r"\b(?:plan|package)\s+(?:limits|caps)\s+(?:the number of\s+)?(?:search\s+)?results\b"
    r"|\bresults\s+(?:are\s+)?(?:limited|capped)\s+(?:by|under)\s+"
    r"(?:(?:your|the)\s+)?(?:current\s+)?(?:plan|package)\b"
    r"|\b(?:plan|package)\s+(?:result\s+)?(?:limit|cap)\s+(?:has been\s+)?reached\b"
    r"|\bonly the first [0-9.,]+ results\b[^.!?\n]*\b(?:plan|package)\b",
    re.IGNORECASE,
)


class GrayHatWarfareHTTPError(RuntimeError):
    """A read failure with a reason safe to persist."""

    def __init__(self, reason: PageReason):
        super().__init__(reason.detail)
        self.reason = reason


def valid_bearer_token(token: str) -> bool:
    return bool(token) and all("!" <= char <= "~" for char in token)


@sensitive_variables()
def read_metadata_page(
    request: PageRequest,
    *,
    token: str,
    limit: int,
    buckets: str | None = None,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, object]:
    """Read the JSON object for a single offset page."""
    offset = _validate_page_request(request, limit)
    if not valid_bearer_token(token):
        raise ValueError("A valid GrayHatWarfare bearer credential is required.")

    params = {"keywords": request.effective_query, "start": offset, "limit": limit}
    if buckets is not None:
        params["buckets"] = buckets

    try:
        with httpx.Client(
            timeout=_TIMEOUT,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
            event_hooks={"response": [_check_status]},
        ) as client:
            response = client.get(
                _FILES_ENDPOINT,
                params=params,
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            )
    except httpx.TimeoutException:
        reason = PageReason(
            code=PageReasonCode.TRANSIENT_ERROR, detail="The GrayHatWarfare request timed out."
        )
    except httpx.DecodingError:
        reason = PageReason(
            code=PageReasonCode.INVALID_RESPONSE,
            detail="GrayHatWarfare returned an unreadable response body.",
        )
    except httpx.RequestError:
        reason = PageReason(
            code=PageReasonCode.TRANSIENT_ERROR,
            detail="The GrayHatWarfare request failed during transport.",
        )
    else:
        try:
            payload = response.json()
        except (ValueError, RecursionError):
            payload = None
        if isinstance(payload, dict):
            return payload
        reason = PageReason(
            code=PageReasonCode.INVALID_RESPONSE,
            detail="GrayHatWarfare did not return a JSON object.",
            http_status=response.status_code,
        )

    # Keep the original HTTPX or decoder exception out of the traceback chain.
    raise GrayHatWarfareHTTPError(reason)


@sensitive_variables()
def read_page(
    request: PageRequest,
    *,
    token: str,
    limit: int,
    buckets: str | None = None,
    transport: httpx.BaseTransport | None = None,
    expected_storage: StorageLocation | None = None,
) -> PageResult:
    """Return one normalized page, preserving safe HTTP failure reasons."""
    try:
        payload = read_metadata_page(
            request, token=token, limit=limit, buckets=buckets, transport=transport
        )
    except GrayHatWarfareHTTPError as error:
        coverage = (
            PageCoverage.RESTRICTED
            if error.reason.code == PageReasonCode.ACCESS_DENIED
            else PageCoverage.FAILED
        )
        return PageResult(request=request, coverage=coverage, reason=error.reason)
    page = normalize_page(request, payload, limit=limit)
    if expected_storage is None:
        return page
    if any(
        reference.storage != expected_storage or reference.name != request.effective_query
        for reference in page.references
    ):
        return PageResult(
            request=request,
            coverage=PageCoverage.RESTRICTED,
            reason=PageReason(
                code=PageReasonCode.FILTER_RESTRICTION,
                detail="GrayHatWarfare returned a reference outside the approved sample.",
            ),
        )
    if any(
        token in value
        for reference in page.references
        for value in (reference.url, reference.provider_id, reference.provider_bucket_id)
        if value is not None
    ):
        return _invalid_page(request, "GrayHatWarfare returned a credential in the metadata.")
    return page


def normalize_page(request: PageRequest, payload: object, *, limit: int) -> PageResult:
    """Normalize an offset response without reading a second page."""
    offset = _validate_page_request(request, limit)
    if not isinstance(payload, dict):
        return _invalid_page(request, "The metadata response must be a JSON object.")

    meta = payload.get("meta")
    files = payload.get("files")
    if not isinstance(meta, dict) or not isinstance(files, list):
        return _invalid_page(request, "The metadata response must contain meta and files.")

    total = meta.get("results")
    notice = meta.get("notice")
    if type(total) is not int or total < 0:
        return _invalid_page(request, "The response did not report a valid result count.")
    if notice is not None and not isinstance(notice, str):
        return _invalid_page(request, "The response contained an invalid coverage notice.")

    query = payload.get("query", {})
    if not isinstance(query, dict):
        return _invalid_page(request, "The response contained an invalid query description.")
    echoed_offset = query.get("start", offset)
    if type(echoed_offset) is not int or echoed_offset != offset:
        return _invalid_page(request, "The response offset did not match the requested offset.")

    end = offset + len(files)
    if len(files) > limit or (files and end > total):
        return _invalid_page(request, "The file count did not match the pagination metadata.")

    references = []
    for row in files:
        reference = _normalize_reference(row)
        if reference is None:
            return _invalid_page(request, "A file was missing its name or storage identity.")
        references.append(reference)
    references = tuple(references)

    if notice and notice.strip():
        if _PLAN_LIMIT_NOTICE.search(notice):
            return PageResult(
                request=request,
                coverage=PageCoverage.RESTRICTED,
                references=references,
                reason=PageReason(
                    code=PageReasonCode.PLAN_LIMIT,
                    detail="GrayHatWarfare reported a plan limit on search results.",
                    http_status=200,
                ),
            )
        return PageResult(
            request=request,
            coverage=PageCoverage.FAILED,
            reason=PageReason(
                code=PageReasonCode.UNKNOWN,
                detail="GrayHatWarfare returned a notice that left coverage uncertain.",
                http_status=200,
            ),
        )
    if end >= total:
        return PageResult(
            request=request,
            coverage=PageCoverage.COMPLETE if references else PageCoverage.EMPTY,
            references=references,
        )
    if end == offset:
        return _invalid_page(request, "The response returned no files before the reported end.")
    if end >= _OFFSET_LIMIT:
        return PageResult(
            request=request,
            coverage=PageCoverage.RESTRICTED,
            references=references,
            reason=PageReason(
                code=PageReasonCode.UNKNOWN,
                detail="The result set exceeds the GrayHatWarfare offset pagination limit.",
                http_status=200,
            ),
        )
    return PageResult(
        request=request,
        coverage=PageCoverage.PARTIAL,
        references=references,
        next_position=end,
    )


def _validate_page_request(request: PageRequest, limit: int) -> int:
    if request.source_id != Source.GRAYHATWARFARE:
        raise ValueError("The page request must use the GrayHatWarfare source.")
    offset = request.position
    if type(offset) is not int or not 0 <= offset < _OFFSET_LIMIT:
        raise ValueError("The GrayHatWarfare offset must be an integer from 0 to 999999.")
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("The GrayHatWarfare page limit must be an integer from 1 to 1000.")
    return offset


def _invalid_page(request: PageRequest, detail: str) -> PageResult:
    return PageResult(
        request=request,
        coverage=PageCoverage.FAILED,
        reason=PageReason(code=PageReasonCode.INVALID_RESPONSE, detail=detail, http_status=200),
    )


def _normalize_reference(row: object) -> NormalizedReference | None:
    if not isinstance(row, dict):
        return None
    name = _metadata_text(row.get("filename"))
    storage_type = _metadata_text(row.get("type"))
    bucket = _metadata_text(row.get("bucket"))
    path = _metadata_text(row.get("fullPath"))
    if not (name and storage_type and bucket and path):
        return None

    size = row.get("size")
    return NormalizedReference(
        name=name,
        url=_metadata_text(row.get("url")),
        storage=StorageLocation(storage_type=storage_type, bucket=bucket, path=path),
        provider_id=_provider_id(row.get("id")),
        provider_bucket_id=_provider_id(row.get("bucketId")),
        size_bytes=size if type(size) is int and 0 <= size <= 2**63 - 1 else None,
        modified_at=_modified_at(row.get("lastModified")),
    )


def _metadata_text(value: object) -> str | None:
    if not isinstance(value, str) or not value or "\x00" in value:
        return None
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return value


def _provider_id(value: object) -> str | None:
    if type(value) is int and value >= 0:
        return str(value)
    return _metadata_text(value)


def _modified_at(value: object) -> datetime | None:
    if type(value) is not int:
        return None
    try:
        return datetime.fromtimestamp(value, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None


def _check_status(response: httpx.Response) -> None:
    # The response hook runs before HTTPX interprets Location or reads the body.
    status = response.status_code
    if status == 200:
        return
    if 300 <= status < 400:
        code = PageReasonCode.INVALID_RESPONSE
        detail = "GrayHatWarfare returned an unexpected redirect status."
    elif status in (401, 403):
        code = PageReasonCode.ACCESS_DENIED
        detail = "GrayHatWarfare denied access to the metadata endpoint."
    elif status == 429:
        code = PageReasonCode.RATE_LIMITED
        detail = "GrayHatWarfare rate limited the request."
    elif status in (408, 500, 502, 503, 504):
        code = PageReasonCode.TRANSIENT_ERROR
        detail = "GrayHatWarfare returned a temporary HTTP error."
    elif 200 <= status < 300:
        code = PageReasonCode.INVALID_RESPONSE
        detail = "GrayHatWarfare returned an unexpected success status."
    else:
        code = PageReasonCode.UNKNOWN
        detail = "GrayHatWarfare returned an unexpected HTTP status."

    retry_after = None
    if code in (PageReasonCode.RATE_LIMITED, PageReasonCode.TRANSIENT_ERROR):
        retry_after = _retry_after_seconds(response.headers.get("Retry-After"))
    raise GrayHatWarfareHTTPError(
        PageReason(code=code, detail=detail, http_status=status, retry_after_seconds=retry_after)
    )


def _retry_after_seconds(value: str | None) -> int | None:
    if not value:
        return None
    value = value.strip()
    try:
        if value.isascii() and value.isdecimal():
            return int(value)
        retry_at = parsedate_to_datetime(value)
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=UTC)
        return max(0, ceil((retry_at - datetime.now(UTC)).total_seconds()))
    except (ValueError, OverflowError):
        return None
