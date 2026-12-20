"""Resolve a selected provenance or redirect URL using local evidence only."""

from dataclasses import dataclass
from hashlib import sha256
import re
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.core.validators import validate_domain_name

from .models import ServerReview


@dataclass(frozen=True)
class OriginIdentity:
    company_id: int
    scheme: str
    hostname: str
    port: int
    unit_kind: str
    unit: str


@dataclass(frozen=True)
class ResolvedOrigin:
    identity: OriginIdentity
    classification: ServerReview.Classification

    @property
    def allows_standing_permission(self):
        return self.identity.unit_kind != "exact_url"


# Match the destination's addressing convention, independently of the discovery source.
_S3 = re.compile(r"(?:(?P<bucket>[a-z0-9.-]+)\.)?s3(?:\.[a-z0-9-]+)?\.amazonaws\.com")
_COMPONENT = re.compile(r"[A-Za-z0-9._-]+")
_WORKSPACE = re.compile(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}")


def _shared_unit(host, path):
    """None means unrecognized host. An empty tuple means unresolved shared unit."""
    s3 = _S3.fullmatch(host)
    if host not in {"github.com", "gitlab.com", "api.getpostman.com"} and not s3:
        return None

    parts = path.removeprefix("/").removesuffix("/").split("/")
    # Ambiguous escaping, empty components or traversal must never widen a grant.
    if any(not _COMPONENT.fullmatch(part) or part in {".", ".."} for part in parts):
        return ()
    if host == "github.com":
        if parts[0].lower() in {"orgs", "users", "settings", "features", "topics", "marketplace",
                                "collections", "sponsors", "enterprises", "site", "login", "search"}:
            return ()
        if len(parts) == 2 or (len(parts) >= 4 and parts[2] in {"blob", "tree", "raw"}):
            return "repository", "/".join(parts[:2]).lower()
    elif host == "gitlab.com":
        if "-" in parts:
            boundary = parts.index("-")
            if (boundary >= 2 and len(parts) > boundary + 2
                    and parts[boundary + 1] in {"blob", "raw", "tree"}):
                return "repository", "/".join(parts[:boundary])
    elif host == "api.getpostman.com":
        if len(parts) == 2 and parts[0] == "workspaces" and _WORKSPACE.fullmatch(parts[1]):
            return "workspace", parts[1].lower()
    elif s3:
        bucket = s3.group("bucket")
        return "bucket", bucket or parts[0]
    return ()


def resolve_origin(*, company, url):
    """Return a company-scoped identity. Missing or malformed destinations cannot be used."""
    if not company.pk or company._state.adding:
        raise ValidationError("Choose a saved company.")
    if not isinstance(url, str) or not url or "\\" in url or any(
        char.isspace() or ord(char) < 32 or ord(char) == 127 for char in url
    ):
        raise ValidationError("A valid absolute destination URL is required.")
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or parsed.username is not None:
            raise ValueError
        host = (parsed.hostname or "").removesuffix(".")
        validate_domain_name(host)
        port = parsed.port if parsed.port is not None else {"http": 80, "https": 443}[parsed.scheme]
    except ValueError as exc:
        raise ValidationError("Invalid destination URL.") from exc

    review = ServerReview.objects.filter(company=company, hostname=host).first()
    classification = ServerReview.Classification.UNCERTAIN
    unit = _shared_unit(host, parsed.path)
    if unit is not None:
        if unit:
            classification = ServerReview.Classification.THIRD_PARTY
    elif review:
        classification = ServerReview.Classification(review.classification)
        if classification != ServerReview.Classification.UNCERTAIN:
            if review.alias_target and _shared_unit(review.alias_target, parsed.path) is not None:
                # The alias alone does not establish a tenant boundary on a shared platform.
                classification = ServerReview.Classification.UNCERTAIN
            else:
                unit = ("server", host)

    if not unit:
        unit = ("exact_url", sha256(url.encode("utf-8")).hexdigest())
    return ResolvedOrigin(OriginIdentity(company.pk, parsed.scheme, host, port, *unit), classification)
