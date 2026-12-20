"""A08–A12 and A19 business path over the real isolated processor."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from hashlib import sha256
import os
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse
from procrastinate.contrib.django import app
from procrastinate.contrib.django.models import ProcrastinateJob
import httpx

from inventory.test_monitor_scenarios import MonitorScenarioTests
from inventory.models import SearchRunStatus

from .downloads import transfer_record
from .models import ContentRequest, DownloadAttempt, PermissionEvent
from .tasks import deliver_content
from .test_workflow import FIXTURES, LocalBody


@skipUnless(os.environ.get("VAMPAMAX_TEST_PROCESSOR") == "1", "requires isolated processor sockets")
class IntegratedAcceptanceTests(MonitorScenarioTests):
    test_scheduled_companies_preserve_checkpoints_and_compare_completed_coverage = None

    def test_inventory_permission_processor_history_and_independent_monitor(self):
        owner = get_user_model().objects.create_user("acceptance-owner")
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(owner)
        content_source = self.sources["bruma"]
        monitor_source = self.sources["orla"]
        self.tick(datetime(2027, 1, 31, 9, tzinfo=UTC))
        self.responses["bruma", 0] = "baseline"
        run = self.scheduled_run("bruma", self.clock.return_value)
        self.complete_delivery(run.pk)
        resource = content_source.resources.get()
        provenance = resource.observations.get().provenance
        detail_url = reverse("companies:inventory_detail", args=[content_source.company_id, resource.pk])
        request_url = reverse("companies:provenance_requests", args=[content_source.company_id, resource.pk, provenance.pk])
        self.assertContains(browser.get(detail_url), request_url)
        page = browser.get(request_url)
        csrf = page.cookies["csrftoken"].value
        created = browser.post(request_url, {"reason": "Review the fictional document.", "csrfmiddlewaretoken": csrf})
        self.assertEqual(created.status_code, 302)
        item = ContentRequest.objects.get(provenance=provenance)
        attempt = item.downloads.get()
        data = (FIXTURES / "mixed.pdf").read_bytes()
        contacts = []

        @asynccontextmanager
        async def local_download(url, *, authorize_contact, deadline):
            self.assertEqual(url, provenance.url)
            self.assertTrue(await authorize_contact(url))
            contacts.append(url)
            yield LocalBody(data)

        # First worker pass must stop at the owner decision without contacting the source.
        with patch("content.downloads.open_download", local_download):
            with app.replace_connector(app.connector.get_worker_connector()):
                with app.open():
                    app.run_worker(queues=["content"], wait=False)
        attempt.refresh_from_db()
        self.assertEqual((attempt.state, contacts), (DownloadAttempt.State.WAITING, []))
        self.assertContains(browser.get(detail_url), "Awaiting download permission")

        # The other company's scheduled cycle still completes through the fictional reader.
        orla_due = datetime(2027, 1, 31, 15, tzinfo=UTC)
        self.tick(orla_due)
        self.process_daily_due(orla_due, orla_due)
        self.assertEqual(monitor_source.search_runs.get().status, SearchRunStatus.COMPLETED)
        self.assertEqual([key for key, _, _ in self.requests], ["bruma", "orla"])

        permission_url = reverse("companies:permission", args=[content_source.company_id, item.pk])
        decision_url = reverse("companies:permission_decide", args=[content_source.company_id, item.pk])
        permission_page = browser.get(permission_url)
        csrf = permission_page.cookies["csrftoken"].value
        allowed = browser.post(decision_url, {
            "action": "once", "decision_id": str(uuid4()), "csrfmiddlewaretoken": csrf,
        })
        self.assertEqual(allowed.status_code, 302)
        with patch("content.downloads.open_download", local_download):
            with app.replace_connector(app.connector.get_worker_connector()):
                with app.open():
                    app.run_worker(queues=["content"], wait=False)
        attempt.refresh_from_db()
        record = transfer_record(attempt)
        self.assertEqual((attempt.state, len(contacts)), (DownloadAttempt.State.COMPLETE, 1))
        self.assertEqual(record["sha256"], sha256(data).hexdigest())
        self.assertEqual(record["workflow"]["cause"], "complete")
        coverage = record["workflow"]["coverage"]
        self.assertEqual((coverage["page_count"], coverage["pages_read"], coverage["partial"]), (3, 2, True))
        self.assertEqual(item.permission_events.filter(action=PermissionEvent.Action.USE).count(), 1)
        self.assertEqual(ProcrastinateJob.objects.filter(
            task_name=deliver_content.name, args={"attempt_id": attempt.pk}, status="succeeded",
        ).count(), 2)
        history = browser.get(detail_url)
        self.assertContains(history, f'id="content-attempt-{attempt.pk}"')
        self.assertContains(history, "2 of 3 pages read")
        self.assertNotContains(history, "Native Juniper")
        self.assertNotContains(history, "Fictional Orchid")
        for socket in ("/run/processor-a/receive.sock", "/run/processor-b/receive.sock"):
            self.assertFalse(Path(socket).with_name(f"{attempt.pk:032x}.active").exists())
        self.assertEqual(contacts, [provenance.url])
