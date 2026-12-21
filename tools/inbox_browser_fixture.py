"""Fictional browser data, session expiry and independent PostgreSQL checks."""

from dataclasses import replace
from datetime import UTC, timedelta
import json
import os
import sys
from unittest.mock import patch

sys.path.insert(0, "/app")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "vampamax.settings")
import django
django.setup()

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.db import connection
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from procrastinate.contrib.django.models import ProcrastinateJob

from analysis.models import Assessment, AssessmentReview, LedgerMovement
from companies.models import Company
from content.models import ContentRequest, DownloadAttempt, PermissionEvent
from inbox.queries import inbox_resources
from inbox.test_fixtures import create_assessment, create_company_query, make_reference, record_page
from notifications.config import SenderConfig
from notifications.delivery import deliver_event
from notifications.models import DeliveryResolution, NotificationEvent, NotificationItem, NotificationPreferences
from notifications.test_acceptance import CHAT, ORIGIN, CheckedTelegram
from notifications.test_events import activate


OWNER = "browser-owner"
COMPANIES = {"desktop": "Bruma Nácar", "mobile": "Orla Junco"}


def check_database(cluster):
    if not __debug__ or settings.TELEGRAM_REAL_ENABLED or settings.INVENTORY_REAL_ENABLED:
        raise RuntimeError("The offline browser fixture requires assertions and disabled providers.")
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_database(), current_user, system_identifier::text, "
                       "inet_server_addr() IS NULL, current_setting('server_version_num') FROM pg_control_system()")
        assert cursor.fetchone() == ("vampamax", "vampamax", cluster, True, "180007")


def alert(preferences, assessment, *, lost):
    event = NotificationItem.record(preferences=preferences, assessment=assessment, alert=True).alert
    transport = CheckedTelegram(lose_next_response=lost)
    transport.expected = (f"Assessment #{assessment.pk}", "High priority · Low confidence")
    status = deliver_event(event_id=event.pk, transport=transport)
    assert status == ("uncertain" if lost else "sent")
    assert deliver_event(event_id=event.pk, transport=transport) is None
    assert transport.attempts == 1
    # Use the actual path extracted at the HTTPX boundary, including the trailing slash.
    assert transport.path == reverse("inbox:assessment_detail", args=[
        event.item.company_id, assessment.resource_id, assessment.pk,
    ])
    return {
        "path": transport.path, "id": assessment.pk, "version": assessment.evidence_version,
        "event": event.pk, "provenance": assessment.provenance_id,
    }


def scenario(preferences, size, name):
    query = create_company_query(name, f"{size}.example")
    company = query.company_source.company
    now = timezone.now()
    baseline = now - timedelta(days=2)
    stable = make_reference("H-16", baseline)
    record_page(query, [stable], baseline)
    first = now - timedelta(days=1)
    original = make_reference("H-17", first)
    rows = record_page(query, [stable, original], first)
    historical = create_assessment(rows["H-17"], priority="high", at=first)
    old_link = alert(preferences, historical, lost=False)

    revised = replace(original, size_bytes=220, modified_at=now)
    rows = record_page(query, [stable, revised, make_reference("H-19", now)], now)
    current = create_assessment(rows["H-17"], priority="high", at=now)
    assert historical.resource_id == current.resource_id and historical.evidence_version != current.evidence_version
    pending = ContentRequest.objects.create(
        company=company, resource=rows["H-19"].resource, provenance=rows["H-19"].provenance,
        reason="Check the fictional third-party publication.",
    )
    return {
        "company": name, "request": pending.pk, "description": historical.result["description"],
        "v1": old_link, "v2": alert(preferences, current, lost=True),
        "reason": f"Verify the original publication context for {name}.",
        "closure": "Avoid a duplicate notification.",
        "verification": f"Checked the fictional chat for {name}.",
    }


@override_settings(TELEGRAM_ALLOWED_HOST="inbox.private.example", TELEGRAM_PRIVATE_ORIGIN=ORIGIN)
def seed():
    assert not Company.objects.exists() and not get_user_model().objects.exists()
    password = sys.stdin.readline().strip()
    assert len(password) >= 32
    get_user_model().objects.create_user(username=OWNER, password=password)
    preferences = activate(NotificationPreferences(), CHAT)
    # Keep real sending disabled. Supply only in-memory inputs in the networkless container.
    config = SenderConfig(origin=ORIGIN, chat_id=CHAT, token="123:fictional_browser")
    with patch("notifications.delivery.load_sender_config", return_value=config):
        cases = {size: scenario(preferences, size, name) for size, name in COMPANIES.items()}
    assert not AssessmentReview.objects.exists()
    print(json.dumps(cases))


def expire():
    now = timezone.now()
    active = Session.objects.get(expire_date__gt=now)
    assert active.get_decoded()["_auth_user_id"] == str(get_user_model().objects.get(username=OWNER).pk)
    active.expire_date = now - timedelta(seconds=1)
    active.save(update_fields=["expire_date"])
    assert not Session.objects.filter(expire_date__gt=now).exists()
    print("ORM: expired the only active owner session on the server.")


def verify(cases):
    owner = get_user_model().objects.get(username=OWNER)
    assert Company.objects.count() == AssessmentReview.objects.count() == DeliveryResolution.objects.count() == 2
    assert NotificationEvent.objects.count() == 4 and ContentRequest.objects.count() == 2
    for size, name in COMPANIES.items():
        case = cases[size]
        company = Company.objects.get(name=name)
        resource = inbox_resources(company).get(path="H-17.pdf")
        v1, v2 = Assessment.objects.filter(resource=resource)
        assert resource.current_assessment_id == v2.pk
        for key, assessment in (("v1", v1), ("v2", v2)):
            assert (assessment.pk, assessment.evidence_version) == (case[key]["id"], case[key]["version"])
            event = NotificationEvent.objects.get(pk=case[key]["event"], item__assessment=assessment)
            attempt = event.attempts.get()
            assert attempt.number == 1 and attempt.possible_send_at and attempt.next_retry_at is None
            if key == "v1":
                assert (event.status, attempt.result, attempt.message_id) == ("sent", "accepted", 1)
            else:
                assert (event.status, attempt.result, attempt.error_code, attempt.message_id) == (
                    "uncertain", "uncertain", "timeout", None,
                )
                closure = attempt.resolution
                assert (closure.reviewer, closure.reason, closure.verification) == (
                    owner, case["closure"], case["verification"],
                )
        review = v1.reviews.get()
        assert (review.reviewer, review.state, review.reason) == (owner, "in_review", case["reason"])
        assert review.reviewed_at.tzinfo == UTC and review.reviewed_at >= v2.assessed_at
        assert v2.review_state == "pending" and not v2.reviews.exists()
        assert ContentRequest.objects.get(pk=case["request"], company=company).status == "pending"
        print(f"ORM {size}: {name}, v1 #{v1.pk} in review with owner, reason and UTC time, "
              f"v2 #{v2.pk} pending. Timeout closed without resend or receipt.")
    for model in (PermissionEvent, DownloadAttempt, LedgerMovement, ProcrastinateJob):
        assert not model.objects.exists(), model.__name__
    print("ORM: no permission changes, downloads, ledger movements or queued jobs.")


if __name__ == "__main__":
    action, cluster = sys.argv[1:]
    check_database(cluster)
    if action == "seed":
        seed()
    elif action == "expire":
        expire()
    elif action == "verify":
        verify(json.load(sys.stdin))
    else:
        raise ValueError("Unknown browser fixture action.")
