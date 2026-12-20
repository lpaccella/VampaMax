"""Transient, permission-gated evidence for a trusted analysis caller.

Before 6.12, only document counts/coverage crossed back from the processor. The
opt-in bridge now carries selected text on the private socket into this module;
only redacted excerpts leave it. Default content jobs still request no text.
No input, entity map, callback or permit is serialized, logged or enqueued here.
Python cannot revoke a string copied by a consumer: callers must consume inside
the window and persist only the redacted assessment/metadata, never input text.
"""

from copy import deepcopy
import asyncio
from dataclasses import dataclass, field
import inspect
import re
import unicodedata

from asgiref.sync import sync_to_async
from django.db.models import F
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from content.models import DownloadAttempt, PageDecision, PermissionEvent, ServerReview
from content.pages import PageScope
from content.processing import ProcessingError, coverage_for_storage
from inventory.models import Provenance

from .pricing import utc_instant
from .schema import validate_coverage


MAX_EXCERPT_CHARACTERS = 500
MAX_EVIDENCE_CHARACTERS = 2000
EVIDENCE_POLICY_VERSION = "evidence-1"


def _normalized(text):
    text = unicodedata.normalize("NFKC", text)
    return "".join(char for char in text if char in "\n\t" or unicodedata.category(char)[0] != "C")


def _useful(text):
    meaningful = re.sub(r"\[[A-Z0-9_]+\]", "", text)
    return len(re.findall(r"[^\W\d_]{2,}", meaningful)) >= 3


@dataclass(frozen=True)
class EvidencePermit:
    """In-memory AI permission supplied by a trusted caller, not an origin grant.

    revalidate checks the caller's current AI policy. Destination and page grants
    are independently rechecked here; one-time access remains tied to its attempt.
    """

    company_id: int
    resource_id: int
    observation_id: int
    provenance_id: int
    expires_at: object
    revalidate: object = field(repr=False)
    allowed_ranges: tuple = ()
    allow_ocr: bool = False
    ai_allowed: bool = False

    def __post_init__(self):
        if any(type(value) is not int or value < 1 for value in (
            self.company_id, self.resource_id, self.observation_id, self.provenance_id,
        )) or not callable(self.revalidate):
            raise ValueError("An exact evidence identity and permission checker are required.")
        object.__setattr__(self, "expires_at", utc_instant(self.expires_at))
        if type(self.allow_ocr) is not bool or type(self.ai_allowed) is not bool:
            raise ValueError("Explicit boolean AI and OCR permissions are required.")
        object.__setattr__(self, "allowed_ranges", tuple(tuple(interval) for interval in self.allowed_ranges))
        end = 0
        for first, last in self.allowed_ranges:
            if type(first) is not int or type(last) is not int or not end < first <= last:
                raise ValueError("Ordered nonoverlapping allowed page ranges are required.")
            end = last


@dataclass(frozen=True)
class RedactionPlan:
    # Approved per-sample review, not a claim that regular expressions find names.
    # Entries are (person|contact|internal|identifier, exact sensitive literal).
    entities: tuple = field(default=(), repr=False)
    entities_reviewed: bool = False

    def __post_init__(self):
        if type(self.entities_reviewed) is not bool or len(self.entities) > 256:
            raise ValueError("An explicit bounded entity review is required.")
        object.__setattr__(self, "entities", tuple(tuple(entry) for entry in self.entities))
        for kind, literal in self.entities:
            if (kind not in ("person", "contact", "internal", "identifier") or not isinstance(literal, str)
                    or not literal.strip() or len(literal) > 1000):
                raise ValueError("A known entity type and nonempty literal are required.")


@dataclass(frozen=True)
class EvidenceFragment:
    page: int | None
    text: str = field(repr=False)


@dataclass
class EvidenceRequest:
    permit: EvidencePermit
    redaction: RedactionPlan = field(repr=False)
    consume: object = field(repr=False)
    limitations: tuple = ("No transient evidence has been delivered.",)
    metadata: dict = field(default_factory=dict)

    def close(self):
        self.redaction = RedactionPlan()


class EvidenceWindow:
    def __init__(self, metadata, fragments, authorized):
        self.metadata = deepcopy(metadata)
        self._fragments = fragments
        self._authorized = authorized
        self._active = True

    def __repr__(self):
        return f"EvidenceWindow(active={self._active})"

    async def read(self):
        """Recheck permission at each read; no content is available after close."""
        if not self._active or not await self._authorized():
            self.close()
            return ()
        return self._fragments

    def close(self):
        self._active = False
        self._fragments = ()
        self._authorized = None


class _Redactor:
    def __init__(self, plan):
        self.plan = plan
        self.labels = {}
        self.counts = {}

    def close(self):
        self.plan = None
        self.labels.clear()
        self.counts.clear()

    @sensitive_variables()
    def label(self, kind, value):
        key = (kind, value.casefold())
        if key not in self.labels:
            self.counts[kind] = self.counts.get(kind, 0) + 1
            self.labels[key] = f"[{kind.upper()}_{self.counts[kind]}]"
        return self.labels[key]

    @sensitive_variables()
    def redact(self, text):
        if not self.plan.entities_reviewed or not isinstance(text, str) or len(text) > 100_000:
            return ""
        text = _normalized(text)
        text = re.sub(r"-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----",
                      "[SECRET_REMOVED]", text, flags=re.S)
        text = re.sub(r"(?im)^.*(?:password|passwd|passcode|secret|credential|api[_ -]?key|token|authorization|connection[_ -]?string)[^\n:=]{0,40}(?:[:=]|\bis\b|\bare\b)[^\n]*$",
                      "[SECRET_REMOVED]", text)
        text = re.sub(r"\bBearer\s+\S+", "[SECRET_REMOVED]", text, flags=re.I)
        text = re.sub(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s<>\"']+", "[URL_REMOVED]", text)
        text = re.sub(r"\b(?:sk-[A-Za-z0-9_-]{10,}|gh[pousr]_[A-Za-z0-9_]{15,}|AKIA[A-Z0-9]{16}|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)\b",
                      "[SECRET_REMOVED]", text)
        for kind, literal in sorted(self.plan.entities, key=lambda entry: -len(entry[1])):
            literal = _normalized(literal)
            if not literal:
                continue
            text = re.sub(re.escape(literal), lambda match: self.label(kind, match[0]), text, flags=re.I)
        text = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", lambda match: self.label("contact", match[0]), text)
        text = re.sub(r"(?<!\w)\+?\d[\d ()-]{6,}\d(?!\w)", lambda match: self.label("identifier", match[0]), text)
        text = re.sub(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", lambda match: self.label("identifier", match[0]), text)
        text = re.sub(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b",
                      lambda match: self.label("identifier", match[0]), text, flags=re.I)
        # Fail closed on residual key blocks or opaque tokens; never truncate a
        # secret before screening the complete bounded page supplied by the reader.
        if re.search(r"PRIVATE KEY|\b[A-Za-z0-9_+/=-]{32,}\b", text, flags=re.I):
            return ""
        if not _useful(text):
            return ""
        return text.strip()


@sync_to_async
def _identity_available(permit, attempt_id=None, scope=None):
    provenance = Provenance.objects.filter(
        pk=permit.provenance_id, observation_id=permit.observation_id,
        observation__resource_id=permit.resource_id,
        observation__resource__company_source__company_id=permit.company_id,
        observation__resource__company_source_id=F("observation__search_run_query__search_run__company_source_id"),
    ).first()
    if provenance is None:
        return False
    if attempt_id is None:
        return True
    attempt = DownloadAttempt.objects.filter(
        pk=attempt_id, request__provenance=provenance, request__resource_id=permit.resource_id,
        request__company_id=permit.company_id, request__status="pending",
    ).first()
    if attempt is None:
        return False
    accesses = list(PermissionEvent.objects.filter(
        downloadhop__attempt=attempt,
    ).select_related("grant"))
    if not accesses:
        return False
    for event in accesses:
        if event.request_id != attempt.request_id or not isinstance(event.origin, dict) or event.origin.get("company_id") != permit.company_id:
            return False
        if event.action == "use":
            if (event.grant_id is None or event.grant.action not in ("once", "standing")
                    or event.grant.request.company_id != permit.company_id or event.origin != event.grant.origin
                    or event.grant.effects.filter(action="revoke").exists()):
                return False
            if event.grant.action == "once" and (
                event.grant.request_id != attempt.request_id or event.grant.url_digest != event.url_digest
            ):
                return False
        elif event.action == "own":
            if not ServerReview.objects.filter(
                company_id=permit.company_id, hostname=event.origin.get("hostname"), classification="confirmed_own",
            ).exists():
                return False
        else:
            return False
    decision = PageDecision.objects.filter(refetch=attempt).first()
    if scope is not None and decision:
        if decision.action not in ("all", "select") or (scope.ocr_if_needed and not decision.ocr_if_needed):
            return False
        ranges = decision.ranges if decision.action == "select" else ((1, decision.page_count),)
        if not all(any(start <= first <= last <= end for start, end in ranges) for first, last in scope.ranges):
            return False
    return True


async def _authorized(permit, attempt_id=None, scope=None):
    if permit.ai_allowed is not True or timezone.now() >= permit.expires_at:
        return False
    try:
        current = permit.revalidate()
        if inspect.isawaitable(current):
            current = await current
        if current is not True or timezone.now() >= permit.expires_at:
            return False
        return await _identity_available(permit, attempt_id, scope)
    except Exception:
        return False


async def preflight_evidence(request, *, company_id, attempt_id):
    """Reject unavailable AI evidence work before a new destination contact."""
    permit = request.permit
    valid = (company_id == permit.company_id and request.redaction.entities_reviewed
             and await _authorized(permit))
    if valid:
        valid = await DownloadAttempt.objects.filter(
            pk=attempt_id, request__company_id=company_id, request__resource_id=permit.resource_id,
            request__provenance_id=permit.provenance_id, request__status="pending",
        ).aexists()
    if not valid:
        request.limitations = ("AI evidence permission unavailable; no new content contact was started.",)
        request.close()
    return valid


def _metadata(permit, coverage, limitations, attempt_id=None):
    if attempt_id is not None:
        details = coverage.get("pages", [])[:1000]
        coverage = {
            "basis": "content", "page_count": coverage.get("page_count"),
            "pages_read": coverage.get("pages_read"), "partial": coverage.get("partial", True),
            "details_truncated": coverage.get("details_truncated", False) or len(coverage.get("pages", [])) > 1000,
            "pages": details, "limits": coverage.get("limits", []), "limitations": list(limitations),
        }
    return {
        "company_id": permit.company_id, "resource_id": permit.resource_id,
        "observation_id": permit.observation_id, "provenance_id": permit.provenance_id,
        "content_attempt_id": attempt_id, "coverage": coverage,
        "limitations": tuple(limitations), "input_policy_version": EVIDENCE_POLICY_VERSION,
    }


@sensitive_variables()
async def _deliver(request, metadata, fragments, authorized):
    request.metadata = deepcopy(metadata)
    request.limitations = metadata["limitations"]
    window = EvidenceWindow(metadata, fragments, authorized)
    try:
        if await authorized():
            remaining = (request.permit.expires_at - timezone.now()).total_seconds()
            async with asyncio.timeout(max(0, remaining)):
                await request.consume(window)
        else:
            request.limitations += ("AI evidence permission expired or was revoked before delivery.",)
    except Exception:
        request.limitations = ("Evidence consumer failed; transient input was discarded.",)
        raise ProcessingError("consumer_failed") from None
    finally:
        window.close()


def _unread_coverage(info):
    return {"format": info.format, "page_count": info.page_count, "pages_read": 0,
            "characters": 0, "estimated_tokens": 0, "partial": True,
            "details_truncated": True, "pages": [], "limits": [], "cause": "complete"}


@sensitive_variables()
async def consume_content_evidence(staged, scope, *, company_id, attempt_id, request, content_sha256=None):
    """Called within the existing content read interval; never refetch implicitly."""
    permit = request.permit
    authorized = lambda: _authorized(permit, attempt_id, scope)
    if company_id != permit.company_id or not await authorized():
        request.limitations = ("AI evidence permission unavailable; no text was requested.",)
        request.redaction = RedactionPlan()
        return _unread_coverage(staged.info)
    ranges = tuple((max(first, start), min(last, end))
                   for first, last in scope.ranges for start, end in permit.allowed_ranges
                   if max(first, start) <= min(last, end))
    if not ranges or (scope.ocr_if_needed and not permit.allow_ocr) or not request.redaction.entities_reviewed:
        request.limitations = ("AI page/OCR permission or reviewed entity list unavailable; no text was requested.",)
        request.redaction = RedactionPlan()
        return _unread_coverage(staged.info)
    selected = PageScope(ranges, scope.ocr_if_needed)
    redactor = _Redactor(request.redaction)

    @sensitive_variables()
    async def consume(coverage, pages):
        fragments, remaining = [], MAX_EVIDENCE_CHARACTERS
        limitations = ["Only redacted partial excerpts are included; complete document text is excluded."]
        for page in pages:
            safe = redactor.redact(page["text"])
            # A short document must not become an accidental full-text export.
            limit = min(MAX_EXCERPT_CHARACTERS, remaining, len(safe) // 2)
            if not safe or limit < 1 or not _useful(safe[:limit]):
                limitations.append("A page excerpt was omitted after sensitive-data or evidentiary-value checks.")
                continue
            fragments.append(EvidenceFragment(page["number"], safe[:limit]))
            remaining -= limit
            if remaining == 0:
                limitations.append("The evidence character limit was reached.")
                break
        if coverage.get("partial"):
            limitations.append("Document coverage is partial; skipped pages were not assessed.")
        if any(page.get("quality") in ("low", "unknown") for page in coverage.get("pages", [])):
            limitations.append("OCR quality is low or unknown on some pages.")
        metadata = _metadata(permit, coverage_for_storage(coverage), tuple(dict.fromkeys(limitations)), attempt_id)
        metadata["content_sha256"] = content_sha256
        metadata["excerpt_pages"] = tuple(fragment.page for fragment in fragments)
        metadata["excerpt_characters"] = sum(len(fragment.text) for fragment in fragments)
        validate_coverage(metadata["coverage"])
        await _deliver(request, metadata, tuple(fragments), authorized)

    try:
        return await staged.read_evidence(selected, consume)
    except Exception:
        request.limitations = ("Transient content was unavailable or processing failed; a fresh authorized read may be required.",)
        raise ProcessingError("consumer_failed") from None
    finally:
        redactor.close()
        request.redaction = RedactionPlan()


@sensitive_variables()
async def consume_indexed_evidence(request, *, previous_attempt_id=None):
    """Use authorized indexed metadata, including when temporary content is gone.

    Durable coverage never contains reconstructable text. A previous attempt is
    referenced for limitations only; this function never downloads or enqueues.
    """
    permit = request.permit
    if not await _authorized(permit):
        request.limitations = ("AI evidence permission unavailable.",)
        request.close()
        return
    provenance = await Provenance.objects.select_related("observation").aget(pk=permit.provenance_id)
    limitations = ["Only indexed metadata is available; document content has not been read in this window."]
    if previous_attempt_id is not None:
        exists = await DownloadAttempt.objects.filter(
            pk=previous_attempt_id, request__provenance_id=permit.provenance_id,
            request__company_id=permit.company_id, request__resource_id=permit.resource_id,
        ).aexists()
        if not exists:
            request.limitations = ("The previous content attempt does not belong to this evidence.",)
            request.close()
            return
        limitations.append("Temporary content was deleted; a fresh authorized read is required for content evidence.")
    redactor = _Redactor(request.redaction)
    fragments = []
    try:
        for text in (provenance.observation.name, provenance.observation.publisher):
            safe = redactor.redact(text)
            if safe:
                fragments.append(EvidenceFragment(None, safe[:MAX_EXCERPT_CHARACTERS]))
            else:
                limitations.append("Indexed prose was omitted because reviewed, useful redaction was unavailable.")
        coverage = {"basis": "indexed_metadata", "page_count": None, "pages_read": None,
                    "partial": False, "details_truncated": False, "pages": [], "limits": [],
                    "limitations": list(dict.fromkeys(limitations))}
        metadata = _metadata(permit, coverage, tuple(dict.fromkeys(limitations)))
        metadata["indexed"] = {
            "observed_at": utc_instant(provenance.observation.observed_at).isoformat(),
            "published_at": (utc_instant(provenance.observation.published_at).isoformat()
                             if provenance.observation.published_at else None),
            "size_bytes": provenance.observation.size_bytes,
            "attribution_confidence": provenance.observation.attribution_confidence,
        }
        await _deliver(request, metadata,
                       tuple(fragments), lambda: _authorized(permit))
    finally:
        redactor.close()
        request.redaction = RedactionPlan()
