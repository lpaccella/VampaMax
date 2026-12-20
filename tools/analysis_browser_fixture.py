"""Offline Stage 6 browser fixture; invoke only in its disposable Compose project."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, "/app")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "vampamax.settings")
import django
django.setup()

import httpx
import psycopg
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.test import override_settings
from django.utils import timezone

from analysis.batches import BatchConditions
from analysis.evidence import EVIDENCE_POLICY_VERSION, EvidencePermit, RedactionPlan
from analysis.estimates import estimate_batch
from analysis.models import (AnalysisAttempt, Assessment, BatchDecision, BudgetExhaustionEvent,
                             InitialBatch, LedgerAttempt, LedgerMovement, MonthlyBudget, PendingReservation)
from analysis.periods import open_period
from analysis.pricing import PriceConcept
from analysis.prompts import PROMPT_VERSION
from analysis.schema import ASSESSMENT_SCHEMA_VERSION
from analysis.test_assessments import result
from analysis.test_batches import BatchFixtures
from analysis.test_estimates import rate, workload
from analysis.workflow import ExecutionContext
from companies.models import Company, Source
from inventory.models import Observation, Provenance

MODEL = "fictional-browser-model"
CONTROL = Path("/run/browser-fixture")
TOKEN = "fictional-browser-provider-key"


def identity():
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_database(), current_user, system_identifier, "
                       "inet_server_addr() IS NULL, current_setting('server_version_num') FROM pg_control_system()")
        row = cursor.fetchone()
    assert (row[0], row[1], row[3], row[4]) == ("vampamax", "vampamax", True, "180007")
    return list(row)


def seed():
    identity()
    assert not Company.objects.exists(), "Expected an empty disposable catalog."
    get_user_model().objects.create_user(username="browser-owner", password="FictionalBrowser6!")
    f = BatchFixtures()
    f.company = Company.objects.create(name="Fictional Stage Six")
    f.source, f.items = f.inventory(f.company, Source.GITHUB)
    load = workload(input_token_cap=5000, output_token_cap=1000)
    f.items = tuple(replace(item, workload=load) if item.workload else item for item in f.items)
    for item in f.items:
        Observation.objects.filter(pk=item.observation_id).update(name="Fictional browser metadata for manual review.")
        Provenance.objects.filter(observation_id=item.observation_id).update(url="https://example.test/fictional.pdf")
    now = timezone.now()
    rates = tuple(replace(rate(concept, amount), model=MODEL, effective_from=now-timedelta(days=1),
                          effective_until=now+timedelta(days=30)) for concept, amount in
                  ((PriceConcept.INPUT, "1000"), (PriceConcept.OUTPUT, "2000")))
    f.estimate = estimate_batch(company_id=f.company.pk, model=MODEL, items=f.items, rates=rates, at=now)
    f.request(conditions=BatchConditions(PROMPT_VERSION, ASSESSMENT_SCHEMA_VERSION, EVIDENCE_POLICY_VERSION))
    MonthlyBudget.objects.create(limit_usd=Decimal(10))
    open_period(now)
    print(json.dumps({"identity": identity(), "company": f.company.pk, "batch": 1}))


def context(*, attempt_id):
    attempt = AnalysisAttempt.objects.select_related("job__member").get(pk=attempt_id)
    member = attempt.job.member
    provenance = Provenance.objects.get(observation_id=member.observation_id)
    version = f"browser-evidence-{member.resource_id}"

    def respond(request):
        assert not connection.in_atomic_block
        body = json.loads(request.content)
        assert body["store"] is False and body["tools"] == []
        with psycopg.connect(**connection.get_connection_params(), autocommit=True) as observer:
            state = observer.execute("SELECT status FROM analysis_analysisattempt WHERE id=%s", [attempt.pk]).fetchone()[0]
            reserved = observer.execute("SELECT sum(m.amount_usd) FROM analysis_ledgermovement m "
                "JOIN analysis_ledgerattempt l ON l.id=m.attempt_id WHERE l.work_id=%s AND m.kind='reservation'",
                [attempt.job_id]).fetchone()[0]
            assert (state, reserved) == ("uncertain", Decimal(7))
        with (CONTROL / "contacts").open("a") as contacts:
            contacts.write(f"{attempt.pk}\n")
        input_tokens = 4000 if member.position == 0 else 5000
        return httpx.Response(200, json={"model": MODEL, "status": "completed", "output": [
            {"type": "message", "role": "assistant", "status": "completed", "content": [
                {"type": "output_text", "text": json.dumps(result())}]}],
            "usage": {"input_tokens": input_tokens, "output_tokens": 1000, "total_tokens": input_tokens+1000,
                      "input_tokens_details": {"cached_tokens": 0}}})

    return ExecutionContext(
        permit=EvidencePermit(member.batch.company_source.company_id, member.resource_id, member.observation_id,
                              provenance.pk, timezone.now()+timedelta(minutes=5), lambda: True, ai_allowed=True),
        redaction=RedactionPlan(entities_reviewed=True), evidence_version=version, current_version=lambda: version,
        count_input_tokens=lambda body: 1000, token=TOKEN, transport=httpx.MockTransport(respond), retention_verified=True,
    )


def deliver():
    identity()
    with (override_settings(ANALYSIS_EXECUTION_CONTEXT=context),
          patch.object(httpx.HTTPTransport, "handle_request", side_effect=AssertionError("Real network forbidden"))):
        call_command("procrastinate", "worker", "--one-shot", "--queues=analysis", "--concurrency=1")


def snapshot(phase):
    contacts = (CONTROL / "contacts").read_text().splitlines()
    period = open_period(timezone.now())
    totals = period.ledger_totals()
    values = {"phase": phase, "identity": identity(), "contacts": contacts,
        "batches": [(batch.version, batch.status) for batch in InitialBatch.objects.order_by("version").select_related("decision")],
        "decisions": list(BatchDecision.objects.order_by("pk").values_list("batch__version", "action")),
        "attempts": list(AnalysisAttempt.objects.order_by("pk").values_list("pk", "status")),
        "assessments": Assessment.objects.count(), "ledger_attempts": LedgerAttempt.objects.count(),
        "movements": LedgerMovement.objects.count(), "available": str(period.available_usd()),
        "consumed": str(totals.consumed_usd), "reserved": str(totals.reserved_usd),
        "limit": str(period.limit_usd), "future_limit": str(MonthlyBudget.objects.get().limit_usd),
        "pending": PendingReservation.objects.filter(resolved_at__isnull=True).count(),
        "events": BudgetExhaustionEvent.objects.count()}
    if phase == "rejected":
        assert values["batches"] == [(1, "rejected"), (2, "pending")]
        assert not contacts and values["movements"] == values["assessments"] == 0
    elif phase == "waiting":
        assert (len(contacts), values["assessments"], values["pending"]) == (1, 1, 1)
        assert (period.available_usd(), totals.consumed_usd, totals.reserved_usd) == (4, 6, 0)
    elif phase == "complete":
        assert (len(contacts), len(set(contacts)), values["assessments"], values["pending"], values["events"]) == (2, 2, 2, 0, 1)
        assert (period.limit_usd, period.available_usd(), totals.consumed_usd, totals.reserved_usd) == (13, 0, 13, 0)
        assert MonthlyBudget.objects.get().limit_usd == 10
        assert values["ledger_attempts"] == 2 and values["movements"] == 12
    else:
        raise ValueError("Unknown snapshot phase")
    with connection.cursor() as cursor:
        for table in ("analysis_assessment", "analysis_analysisattempt", "analysis_analysisjob",
                      "analysis_initialbatch", "analysis_ledgermovement", "procrastinate_jobs"):
            cursor.execute(f"SELECT row_to_json(row)::text FROM {table} row")
            for (stored,) in cursor.fetchall():
                assert TOKEN not in stored and "Fictional browser metadata for manual review." not in stored
    print(json.dumps(values, sort_keys=True))


if __name__ == "__main__":
    if sys.argv[1] == "seed":
        seed()
    elif sys.argv[1] == "deliver":
        deliver()
    else:
        snapshot(sys.argv[1])
