"""Follow permission-gated redirects and hand the final response to a streaming consumer."""

import asyncio
import json
from dataclasses import asdict
from hashlib import sha256
from urllib.parse import urldefrag, urljoin
from urllib.request import HTTPRedirectHandler

from asgiref.sync import sync_to_async
from django.db import transaction

from companies.credentials import decrypt_credential, encrypt_credential
from .models import ContentRequest, DownloadAttempt, DownloadHop
from .origins import resolve_origin
from .permissions import authorize_access, permission_available
from .temporary import ABSOLUTE_BYTES, ORDINARY_BYTES, SizeLimit, TransferRecord, consume_bounded
from .transport import DownloadError, _target, open_download


State = DownloadAttempt.State
MAX_REDIRECTS = HTTPRedirectHandler.max_redirections
REDIRECT_CODES = {301, 302, 303, 307, 308}


def create_attempt(*, company_id, request_id):
    request = ContentRequest.objects.select_related("provenance").get(pk=request_id, company_id=company_id)
    return request.downloads.create(checkpoint=encrypt_credential(request.provenance.url))


def _prepare(attempt, url):
    request = ContentRequest.objects.select_related("company").get(pk=attempt.request_id)
    if request.status == ContentRequest.Status.REJECTED:
        return None, State.REJECTED
    resolved = resolve_origin(company=request.company, url=url)
    digest = sha256(url.encode()).hexdigest()
    hops = attempt.hops
    hop = hops.filter(url_digest=digest).first()
    if (hop and hop.access_id) or (not hop and hops.count() > MAX_REDIRECTS):
        raise DownloadError("Redirect loop or hop limit reached.")
    if not hop:
        hop = hops.create(origin=asdict(resolved.identity), url_digest=digest)
    if not permission_available(request, resolved, digest):
        return hop, State.WAITING
    return hop, State.RUNNING


@sync_to_async
@transaction.atomic
def _claim(company_id, attempt_id):
    attempt = DownloadAttempt.objects.select_for_update().get(pk=attempt_id, request__company_id=company_id)
    if attempt.state not in (State.READY, State.WAITING) or transfer_record(attempt) is not None:
        raise DownloadError("Download attempt is unavailable.")
    attempt.state = State.RUNNING
    attempt.save(update_fields=["state"])
    return attempt


def _redirect(url, headers):
    locations = headers.get_list("location")
    if len(locations) != 1 or not locations[0] or any(
        c.isspace() or ord(c) < 32 or ord(c) == 127 for c in locations[0]
    ):
        raise DownloadError("Invalid redirect location.")
    try:
        destination = urljoin(url, locations[0])
        _target(destination)
        return urldefrag(destination).url
    except ValueError:
        raise DownloadError("Invalid redirect location.") from None


_RECORD_PREFIX = b"transfer-v1:"


def transfer_record(attempt):
    """Read the final transfer evidence. Older and redirect checkpoints have none."""
    checkpoint = bytes(attempt.checkpoint)
    if checkpoint.startswith(_RECORD_PREFIX):
        return json.loads(checkpoint[len(_RECORD_PREFIX):])
    return None


async def run_attempt(*, company_id, attempt_id, consume, size_exception_for_attempt=None):
    """A trusted caller may supply the ID of the attempt individually approved for size."""
    attempt = await _claim(company_id, attempt_id)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + attempt.remaining_seconds
    state = State.FAILED
    approved = type(size_exception_for_attempt) is int and size_exception_for_attempt == attempt.pk
    record = TransferRecord(limit=ABSOLUTE_BYTES if approved else ORDINARY_BYTES)
    size_wait = False
    try:
        url = decrypt_credential(attempt.checkpoint)
        while True:
            _target(url)
            hop, outcome = await sync_to_async(_prepare)(attempt, url)
            if outcome != State.RUNNING:
                state = outcome
                break

            record.indexed_bytes = await ContentRequest.objects.filter(pk=attempt.request_id).values_list(
                "provenance__observation__size_bytes", flat=True
            ).aget()
            record.check_size(record.indexed_bytes)

            async def authorize(destination):
                event = await sync_to_async(authorize_access)(
                    company_id=company_id, request_id=attempt.request_id, url=destination, hop_id=hop.pk
                )
                if event is None:
                    raise _PermissionChanged
                return True

            # Each call constructs fresh headers and has no shared cookie jar.
            async with open_download(url, authorize_contact=authorize, deadline=deadline) as response:
                await DownloadHop.objects.filter(pk=hop.pk).aupdate(status_code=response.status_code)
                if response.status_code not in REDIRECT_CODES:
                    await consume_bounded(response, consume, record)
                    state = State.COMPLETE
                    break
                url = _redirect(url, response.headers)
                attempt.checkpoint = encrypt_credential(url)
    except SizeLimit as exc:
        record.cause = exc.cause
        size_wait = exc.cause == "size_decision_required"
        state = State.WAITING if size_wait else State.FAILED
    except asyncio.CancelledError:
        record.cause = "cancelled"
        raise
    except DownloadError as exc:
        if record.cause != "consumer_failed":
            record.cause = "timeout" if str(exc) == "Download timed out." else "transport_failed"
        raise
    except _PermissionChanged:
        rejected = await ContentRequest.objects.filter(pk=attempt.request_id, status="rejected").aexists()
        state = State.REJECTED if rejected else State.WAITING
    finally:
        attempt.state = state
        attempt.remaining_seconds = max(0, deadline - loop.time())
        if state in (State.COMPLETE, State.FAILED) or size_wait:
            attempt.checkpoint = _RECORD_PREFIX + json.dumps(asdict(record)).encode("ascii")
        elif state != State.WAITING:
            attempt.checkpoint = b""
        await attempt.asave(update_fields=["state", "checkpoint", "remaining_seconds"])
    return state


class _PermissionChanged(Exception):
    pass


@transaction.atomic
def decide_redirect(*, company_id, attempt_id, hop_id, action, decision_id):
    """Decide on the displayed pending hop, scoped to this investigation."""
    from .permissions import record_decision

    attempt = DownloadAttempt.objects.select_for_update().get(
        pk=attempt_id, request__company_id=company_id, state=State.WAITING
    )
    if transfer_record(attempt) is not None:
        raise DownloadError("Attempt is waiting for a size decision.")
    hop = attempt.hops.get(pk=hop_id, access__isnull=True)
    event = record_decision(
        company_id=company_id, request_id=attempt.request_id, action=action,
        decision_id=decision_id, url=decrypt_credential(attempt.checkpoint),
    )
    if action == "reject":
        hop.rejection = event
        hop.save(update_fields=["rejection"])
        attempt.state = State.REJECTED
        attempt.checkpoint = b""
        attempt.save(update_fields=["state", "checkpoint"])
    return event
