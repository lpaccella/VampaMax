"""Owner decisions and the final permission check for one destination contact."""

from dataclasses import asdict
from hashlib import sha256

from django.core.exceptions import ValidationError
from django.db import transaction

from companies.models import Company

from .models import ContentRequest, PermissionEvent, ServerReview
from .origins import resolve_origin


Action = PermissionEvent.Action


def _locked_request(company_id, request_id):
    # All writers take the same investigation lock, including checks from other
    # requests using a standing grant. No lock is held during destination I/O.
    Company.objects.select_for_update(no_key=True).get(pk=company_id)
    return ContentRequest.objects.select_for_update(of=("self",)).select_related(
        "company", "provenance"
    ).get(company_id=company_id, pk=request_id)


def _standing_grants(company_id, origin):
    return PermissionEvent.objects.filter(
        request__company_id=company_id, origin=origin, action=Action.STANDING
    ).exclude(effects__action=Action.REVOKE)


def _unused_once(request, origin, digest):
    return request.permission_events.filter(
        action=Action.ONCE, origin=origin, url_digest=digest
    ).exclude(effects__action=Action.USE)


@transaction.atomic
def record_decision(*, company_id, request_id, action, decision_id, url=None):
    """Reuse the submitted UUID on retries, including retries after consumption."""
    if action not in (Action.ONCE, Action.STANDING, Action.REJECT) or decision_id is None:
        raise ValidationError("Choose a permission decision and supply its identifier.")
    request = _locked_request(company_id, request_id)
    destination = request.provenance.url if url is None else url
    resolved = resolve_origin(company=request.company, url=destination)
    digest = sha256(destination.encode("utf-8")).hexdigest()
    prior = request.permission_events.filter(decision_id=decision_id).first()
    if prior:
        if prior.action != action or prior.url_digest != digest:
            raise ValidationError("This decision identifier already describes a different decision.")
        return prior
    if request.status == ContentRequest.Status.REJECTED:
        raise ValidationError("This request has ended.")
    origin = asdict(resolved.identity)
    if action == Action.STANDING:
        if not resolved.allows_standing_permission:
            raise ValidationError("A standing permission requires an identified origin.")
        if _standing_grants(company_id, origin).exists():
            raise ValidationError("This origin already has standing permission.")
    if action == Action.ONCE and _unused_once(request, origin, digest).exists():
        raise ValidationError("This request already has unused permission for this URL.")
    if action == Action.REJECT:
        request.status = ContentRequest.Status.REJECTED
        request.save(update_fields=["status"])
    return request.permission_events.create(
        action=action, decision_id=decision_id, origin=origin, url_digest=digest
    )


@transaction.atomic
def revoke_permission(*, company_id, grant_id):
    """Revoke this particular standing decision, even if a later grant exists."""
    Company.objects.select_for_update(no_key=True).get(pk=company_id)
    grant = PermissionEvent.objects.get(
        pk=grant_id, action=Action.STANDING, request__company_id=company_id
    )
    event, _ = grant.effects.get_or_create(
        action=Action.REVOKE,
        defaults={"request_id": grant.request_id, "origin": grant.origin, "url_digest": grant.url_digest},
    )
    return event


@transaction.atomic(durable=True)
def authorize_access(*, company_id, request_id, url=None, hop_id=None):
    """Call after other preflight checks, immediately before each contact.

    A returned event authorizes one contact. None blocks contact. The record
    must commit before returning, even if the caller subsequently crashes.
    """
    request = _locked_request(company_id, request_id)
    if request.status == ContentRequest.Status.REJECTED:
        return None
    destination = request.provenance.url if url is None else url
    resolved = resolve_origin(company=request.company, url=destination)
    origin = asdict(resolved.identity)
    digest = sha256(destination.encode("utf-8")).hexdigest()
    grant = None
    action = Action.OWN
    if resolved.classification != ServerReview.Classification.OWN:
        grant = _unused_once(request, origin, digest).first()
        if grant is None and resolved.allows_standing_permission:
            grant = _standing_grants(company_id, origin).first()
        if grant is None:
            return None
        action = Action.USE
    event = request.permission_events.create(action=action, grant=grant, origin=origin, url_digest=digest)
    if hop_id is not None:
        from .models import DownloadHop

        updated = DownloadHop.objects.filter(
            pk=hop_id, attempt__request=request, url_digest=digest, access__isnull=True
        ).update(access=event, origin=origin)
        if updated != 1:
            raise ValidationError("This download hop cannot be authorized.")
    return event


def permission_available(request, resolved, digest):
    """Advisory check before DNS. authorize_access repeats it under lock."""
    if request.status == ContentRequest.Status.REJECTED:
        return False
    if resolved.classification == ServerReview.Classification.OWN:
        return True
    origin = asdict(resolved.identity)
    return _unused_once(request, origin, digest).exists() or (
        resolved.allows_standing_permission and _standing_grants(request.company_id, origin).exists()
    )
