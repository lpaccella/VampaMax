"""Offline Stage 7 acceptance with real PostgreSQL queues and HTTPX boundaries.

analysis.test_acceptance covers the A14 reservation race and A15 month rollover
separately. A17 here replays work through a second one-shot worker, without
killing a process during the request.
"""

from datetime import datetime, timedelta
from decimal import Decimal
import json
from unittest.mock import patch
from uuid import uuid4

import httpx
from django.core.management import call_command
from django.test import TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from procrastinate.contrib.django.models import ProcrastinateJob

from analysis import test_acceptance, test_incremental
from analysis.budget import reserve, settle
from analysis.models import (
    AnalysisAttempt, Assessment, BudgetExhaustionEvent, IncrementalVersion, LedgerAttempt,
    LedgerMovement, MonthlyBudget, PendingReservation,
)
from analysis.periods import open_period
from analysis.pricing import PriceConcept
from analysis.tasks import resume_tick
from analysis.test_assessments import result
from analysis.test_estimates import rate, workload
from companies.models import Company
from inbox.test_fixtures import ScenarioClock, create_company_query
from inventory.connectors import grayhatwarfare
from inventory.services import process_search_page, start_search
from inventory.tasks import monitor_tick, run_search_page
from jobs.testing import clean_created_queue_rows_after_test

from . import dispatch
from .models import DeliveryAttempt, EventKind, NotificationEvent, NotificationItem, NotificationPreferences
from .tasks import deliver_notification, notification_tick
from .test_events import CUTOFF, activate
from .test_fixtures import DeliveryTransport


ORIGIN = "https://inbox.private.example"
CHAT = 761298341
DAY = timedelta(days=1)


def reference(code, *, revision=1):
    return {
        "id": code, "type": "aws", "bucket": "fictional", "fullPath": f"{code}.pdf",
        "filename": f"Fictional confidential publication {code}.pdf",
        "url": f"https://archive.example/{code}.pdf", "size": 100 * revision,
        "lastModified": int((CUTOFF - (5 - revision) * DAY).timestamp()),
    }


STABLE = reference("H-16")
HIGH = reference("H-17")
PUBLIC = dict(reference("H-18"), filename="Fictional contract intentionally published in the register.pdf")


class CheckedTelegram(DeliveryTransport):
    """Inspect the outgoing request transiently. Keep only the private route and count."""

    expected = ()
    path = None

    def _respond(self, request):
        body = json.loads(request.content)
        text = body["text"]
        link = text.splitlines()[-1]
        valid = (
            body["chat_id"] == CHAT and body["link_preview_options"] == {"is_disabled": True}
            and link.startswith(ORIGIN + "/") and all(part in text for part in self.expected)
            and not any(marker in text.lower() for marker in (
                "archive.example", "fictional", "password=", "confidential", str(CHAT),
            ))
        )
        self.path = link.removeprefix(ORIGIN) if valid else None
        return super()._respond(request)


class AcceptanceFlow(test_acceptance.PrivateAcceptance):
    # Share the Stage 6 fictional pricing and Responses boundary, including the
    # independent connection that checks the committed reservation before I/O.
    price = test_incremental.IncrementalTests.price
    context = test_incremental.IncrementalTests.context
    respond = test_acceptance.IncrementalAcceptanceTests.respond

    def setUp(self):
        super().setUp()
        clean_created_queue_rows_after_test(self)
        self.addCleanup(setattr, dispatch, "_last_cutoff", dispatch._last_cutoff)
        clock = self.clock = ScenarioClock()

        class ScenarioDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return clock().astimezone(tz)

        # Also drive model defaults that captured timezone.now at import.
        self.enterContext(patch.object(timezone, "datetime", ScenarioDateTime))
        self.private_session()
        self.source = create_company_query("Bruma Nácar", "bruma.example").company_source
        self.company = self.source.company
        self.inbox = reverse("inbox:list", args=[self.company.pk])
        self.priced_at = clock()
        self.rates = tuple(rate(concept, amount, model=test_incremental.MODEL) for concept, amount in (
            (PriceConcept.INPUT, "1000"), (PriceConcept.OUTPUT, "2000"),
        ))
        self.load = workload()
        self.calls, self.factory_calls, self.outputs = [], [], {}
        self.denied, self.unknown_usage, self.usage = set(), False, None
        self.estimate_transform = lambda estimate: estimate
        MonthlyBudget.objects.create(limit_usd=10)
        self.telegram = CheckedTelegram()
        self.enterContext(patch("notifications.tasks._TelegramTransport", return_value=self.telegram))
        self.enterContext(patch("notifications.config._read_token", return_value="123:fictional_acceptance"))
        # The sender gate is scoped to the offline task with both boundaries replaced.
        self.enterContext(self.settings(
            ANALYSIS_EXECUTION_CONTEXT=self.context, INVENTORY_REAL_ENABLED=False,
            TELEGRAM_SENDER=True, TELEGRAM_REAL_ENABLED=True, TELEGRAM_TOKEN_FILE=None,
            TELEGRAM_ALLOWED_HOST="inbox.private.example", TELEGRAM_PRIVATE_ORIGIN=ORIGIN,
        ))
        self.preferences = activate(NotificationPreferences(), CHAT)

    def observe(self, *rows, scheduled=False):
        requests = []

        def metadata(request):
            requests.append(request.url.params["keywords"])
            return httpx.Response(200, json={"meta": {"results": len(rows)}, "files": rows})

        def reader(request):
            return grayhatwarfare.read_page(
                request, limit=10, token="fictional-index", transport=httpx.MockTransport(metadata),
            )

        if scheduled:
            due = self.clock()
            Company.objects.filter(pk=self.company.pk).update(
                monitor_active=True, monitor_next_due_at=due, monitor_anchor_day=due.day,
                monitor_anchor_time=due.time(), time_zone="UTC",
                monitoring_interval=Company.MonitoringInterval.TWENTY_FOUR_HOURS,
            )
            monitor_tick(timestamp=int(due.timestamp()))
            run = self.company.monitor_cycles.get(due_at=due).participations.get().search_run
            job = ProcrastinateJob.objects.get(task_name=run_search_page.name, args__search_run_id=run.pk)
            # Scheduled workers require live approval. Exercise the normal
            # checkpoint consumer with the queued identifiers and offline reader.
            process_search_page(**job.args, read_page=reader)
            self.company.refresh_from_db()
            self.assertTrue(self.company.monitor_active)
            self.assertEqual(self.company.monitor_next_due_at, due + DAY)
        else:
            with self.settings(INVENTORY_PAGE_READER=reader):
                run = start_search(self.source.pk)
                self.drain("inventory")
        run.refresh_from_db()
        self.assertEqual(requests, [self.company.name])
        self.assertEqual((run.status, run.coverage, run.request_count), ("completed", "complete", 1))
        query = run.queries.get()
        self.assertEqual((query.pages_processed, query.reference_count), (1, len(rows)))
        return {obs.provenance.provider_id: obs for obs in query.observations.select_related("provenance")}

    def drain(self, queue):
        call_command("procrastinate", "worker", "--one-shot", f"--queues={queue}")

    def tick(self):
        notification_tick(timestamp=int(self.clock().timestamp()))

    def deliver(self, event, *expected, lost=False):
        job = ProcrastinateJob.objects.get(task_name=deliver_notification.name, args__event_id=event.pk)
        self.assertEqual((job.status, job.args), ("todo", {"event_id": event.pk}))
        self.telegram.expected = expected
        self.telegram.lose_next_response = lost
        before = self.telegram.attempts
        self.drain("notifications")
        job.refresh_from_db()
        event.refresh_from_db()
        self.assertEqual((job.status, self.telegram.attempts), ("succeeded", before + 1))
        self.assertIsNotNone(self.telegram.path, "Unexpected Telegram payload.")
        attempt = event.attempts.get()
        self.assertEqual(attempt.number, 1)
        self.assertIsNotNone(attempt.possible_send_at)
        if lost:
            self.assertEqual((event.status, attempt.result, attempt.error_code, attempt.message_id),
                             ("uncertain", "uncertain", "timeout", None))
        else:
            self.assertEqual((event.status, attempt.result, attempt.message_id),
                             ("sent", "accepted", self.telegram.attempts))
        return self.telegram.path

    def assessed(self, observation):
        version = IncrementalVersion.objects.get(observation=observation, incremental=True)
        assessment = Assessment.objects.get(observation=observation, automatic=True)
        item = NotificationItem.objects.get(assessment=assessment)
        self.assertEqual((item.company_id, item.resource_id, assessment.resource_id, assessment.provenance_id),
                         (self.company.pk, observation.resource_id, observation.resource_id, observation.provenance.pk))
        self.assertEqual((item.evidence_version, assessment.evidence_version), (version.evidence_version,) * 2)
        attempt = version.analysis_job.attempts.get()
        self.assertEqual(attempt.status, "completed")
        self.assertTrue(LedgerAttempt.objects.filter(
            work_id=attempt.job_id, attempt_number=attempt.number, company=self.company,
        ).exists())
        self.assertEqual(self.calls.count((observation.resource_id, version.evidence_version)), 1)
        self.assertEqual(assessment.review_state, "pending")
        return assessment


class NotificationAcceptanceTests(AcceptanceFlow, TransactionTestCase):
    def test_a16_immediate_alert_then_one_summary_and_a_quiet_monitor_day(self):
        self.observe(STABLE)
        current = self.observe(STABLE, HIGH, PUBLIC)
        self.outputs[current["H-18"].resource_id] = result(priority="medium", confidence="high")
        self.worker()
        high, medium = self.assessed(current["H-17"]), self.assessed(current["H-18"])
        alert = NotificationEvent.objects.get()
        self.assertEqual((alert.kind, alert.item.assessment_id, alert.created_at),
                         (EventKind.ALERT, high.pk, high.assessed_at))
        self.assertEqual(alert.recipient, self.preferences.confirmed_recipient)
        self.assertLess(alert.created_at, CUTOFF)
        self.assertEqual(self.telegram.attempts, 0)
        path = self.deliver(alert, "Possible exposure", "High priority · Low confidence",
                            f"Resource #{high.resource_id} · Assessment #{high.pk}")
        self.assertEqual(path, reverse("inbox:assessment_detail", args=[self.company.pk, high.resource_id, high.pk]))
        self.tick()
        self.assertEqual(NotificationEvent.objects.count(), 1)
        self.clock.advance(CUTOFF - self.clock())
        self.tick()
        self.tick()
        summary = NotificationEvent.objects.get(kind=EventKind.SUMMARY)
        self.assertEqual((summary.cutoff_at, summary.time_zone), (CUTOFF, "Europe/Paris"))
        self.assertCountEqual(summary.members.values_list(
            "item__assessment_id", "item__evidence_version", "already_alerted",
        ), [(high.pk, high.evidence_version, True), (medium.pk, medium.evidence_version, False)])
        self.assertEqual(self.deliver(
            summary, "2 changes · 1 already alerted",
            f"Assessment #{high.pk} · High priority · Low confidence · Already alerted",
            f"Assessment #{medium.pk} · Medium priority · High confidence · New",
        ), self.inbox)
        self.assertContains(self.client.get(self.inbox), "Pending review", count=2)
        self.clock.advance(DAY - timedelta(minutes=5))
        self.observe(STABLE, HIGH, PUBLIC, scheduled=True)
        self.worker()
        self.clock.advance(timedelta(minutes=5))
        self.tick()
        self.drain("notifications")
        self.assertEqual((len(self.calls), Assessment.objects.count(), NotificationItem.objects.count()), (2, 2, 2))
        self.assertEqual((NotificationEvent.objects.count(), DeliveryAttempt.objects.count(), self.telegram.attempts),
                         (2, 2, 2))
        history = self.client.get(reverse("notifications:history"))
        for event in (alert, summary):
            self.assertContains(history, f"N-{event.pk} · {event.get_kind_display()}")
            self.assertContains(history, f"Message ID {event.attempts.get().message_id}")

    def test_a17_lost_response_stays_uncertain_across_replayed_delivery_and_ticks(self):
        self.observe(STABLE)
        observation = self.observe(HIGH)["H-17"]
        self.worker()
        assessment = self.assessed(observation)
        event = NotificationEvent.objects.get(kind=EventKind.ALERT)
        self.assertEqual(event.item.assessment_id, assessment.pk)
        path = self.deliver(event, "Possible exposure", lost=True)
        attempt = event.attempts.get()
        self.clock.advance(timedelta(minutes=5))
        self.tick()
        replay = deliver_notification.defer(event_id=event.pk)
        self.drain("notifications")
        self.assertEqual(ProcrastinateJob.objects.get(pk=replay).status, "succeeded")
        self.tick()
        self.assertEqual(self.telegram.attempts, 1)
        self.assertEqual(NotificationEvent.objects.get(status="uncertain").pk, event.pk)
        self.assertEqual(DeliveryAttempt.objects.get(result="uncertain", message_id=None).pk, attempt.pk)
        history = self.client.get(reverse("notifications:history"))
        for text in (f"N-{event.pk} · Immediate alert", "Private chat ••••", "Delivery uncertain",
                     "Timeout after possible submission", "Review pending", f'href="{path}"',
                     attempt.started_at.strftime("%Y-%m-%d %H:%M:%S UTC")):
            self.assertContains(history, text)
        self.assertContains(history, "Attempt 1", count=1)
        self.assertNotContains(history, "Message ID")

    def test_a14_a15_one_budget_receipt_while_monitor_runs_then_one_resumption(self):
        self.observe(STABLE)
        period = open_period(self.clock())
        first = reserve(period_id=period.pk, company_id=self.company.pk, work_id=uuid4(),
                        attempt_number=1, amounts_usd={"ai": Decimal(7)})
        self.assertEqual(period.available_usd(), 3)
        self.load = workload(input_token_cap=5000, output_token_cap=1000)
        self.usage = {"input_tokens": 5000, "output_tokens": 1000, "total_tokens": 6000,
                      "input_tokens_details": {"cached_tokens": 0}}
        second = self.observe(STABLE, PUBLIC)["H-18"]
        self.outputs[second.resource_id] = result(priority="medium", confidence="high")
        self.worker()
        waiting = AnalysisAttempt.objects.get(status="pending")
        episode = BudgetExhaustionEvent.objects.get()
        self.assertEqual(PendingReservation.objects.get(work_id=waiting.job_id).event, episode)
        notice = NotificationEvent.objects.get(kind=EventKind.BUDGET, exhaustion=episode)
        self.assertEqual(self.deliver(notice, "Analysis budget exhausted", "Monitoring continues"),
                         reverse("companies:list"))
        self.observe(STABLE, PUBLIC, scheduled=True)
        settle(attempt_id=first.attempt_id, outcome="billed", amounts_usd={"ai": Decimal(6)})
        for _ in range(2):
            resume_tick(timestamp=int(self.clock().timestamp()))
            self.worker()
        self.clock.advance(CUTOFF - self.clock())
        self.tick()
        self.drain("notifications")
        self.assertEqual((self.calls, LedgerAttempt.objects.count(), self.telegram.attempts), ([], 1, 1))
        self.assertEqual(self.factory_calls, [waiting.pk] * 3)
        self.assertEqual((period.ledger_totals().consumed_usd, period.ledger_totals().reserved_usd), (6, 0))
        self.assertEqual(NotificationEvent.objects.get(status="sent"), notice)
        self.assertEqual(LedgerMovement.objects.get(attempt_id=first.attempt_id, kind="release").amount_usd, 1)
        url = reverse("analysis:budget", args=[self.company.pk])
        page = self.client.get(url)
        self.assertEqual((page.context["balance"], len(page.context["pending"]), period.available_usd()), (4, 1, 4))

        self.assertRedirects(self.post_action(url, {"mode": "finite", "limit_usd": "13"}), url)
        for _ in range(2):
            resume_tick(timestamp=int(self.clock().timestamp()))
            self.worker()
        self.drain("notifications")
        self.assessed(second)
        self.assertEqual((len(self.calls), Assessment.objects.count(), LedgerAttempt.objects.count()), (1, 1, 2))
        ledger = LedgerAttempt.objects.get(work_id=waiting.job_id, period=period)
        self.assertCountEqual(LedgerMovement.objects.filter(attempt=ledger, concept="ai").values_list(
            "kind", "amount_usd"), [("reservation", 7), ("charge", 7), ("release", 0)])
        closed = BudgetExhaustionEvent.objects.get()
        self.assertEqual(closed.pk, episode.pk)
        self.assertIsNotNone(closed.resolved_at)
        self.assertEqual(NotificationEvent.objects.get(), notice)
        self.assertEqual((DeliveryAttempt.objects.count(), self.telegram.attempts), (1, 1))
        page = self.client.get(url)
        self.assertEqual((page.context["totals"].consumed_usd, page.context["balance"],
                          len(page.context["pending"])), (13, 0, 0))
