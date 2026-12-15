"""Prepare and observe the disposable two-page inventory restart rehearsal."""

import json
import os
import re
from pathlib import Path
from time import monotonic, sleep

import httpx
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.test import override_settings
from procrastinate.contrib.django.models import ProcrastinateEvent, ProcrastinateJob

from companies.models import Company, CompanyQuery, Source
from inventory.connectors.grayhatwarfare import read_page
from inventory.models import Resource, SearchRun
from inventory.runner import next_pending_query
from inventory.services import start_search
from inventory.tasks import run_search_page


GATE = Path("/run/inventory-smoke/hold")
SLEEP_QUERY = "SELECT pg_sleep(%s) /* inventory smoke: second page */"
FIXTURES = settings.BASE_DIR / "inventory/fixtures/grayhatwarfare_pages.json"


def fixture_reader(rows, timeout):
    def respond(request):
        offset = int(request.url.params["start"])
        if offset not in (0, 1) or request.url.params["limit"] != "1":
            raise ValueError("Unexpected fixture page request.")
        if offset == 1 and GATE.exists():
            # Visible to a second connection while the second page is uncommitted.
            with connection.cursor() as cursor:
                cursor.execute(SLEEP_QUERY, [2 * timeout + 30])
            raise RuntimeError("The second-page gate expired before interruption.")
        return httpx.Response(200, json={
            "query": {"start": offset, "limit": 1},
            "meta": {"results": 2},
            "files": [rows[offset]],
        })

    def read(request):
        return read_page(
            request, token="fictional-smoke", limit=1, transport=httpx.MockTransport(respond)
        )

    return read


def snapshot(run_id):
    run = SearchRun.objects.get(pk=run_id)
    query = run.queries.get()
    deliveries = ProcrastinateJob.objects.filter(
        task_name=run_search_page.name, args__search_run_id=run_id,
    ).order_by("pk")
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT EXISTS (SELECT FROM pg_stat_activity WHERE datname = current_database() "
            "AND wait_event = 'PgSleep' AND query LIKE %s)", ["%/* inventory smoke: second page */%"],
        )
        waiting = cursor.fetchone()[0]
    return {
        "run": run.pk, "query": query.pk, "status": run.status, "coverage": run.coverage,
        "query_coverage": query.coverage, "requests": run.request_count, "position": query.position,
        "pages": query.pages_processed, "references": query.reference_count,
        "pending": next_pending_query(run) is not None, "waiting_at_gate": waiting,
        "paths": list(Resource.objects.filter(company_source=run.company_source)
                      .order_by("pk").values_list("path", flat=True)),
        "observations": query.observations.count(),
        "deliveries": [
            {"id": job.pk, "offset": job.args["expected_position"], "worker": job.worker_id,
             "status": job.status, "retries": ProcrastinateEvent.objects.filter(
                 job_id=job.pk, type="deferred_for_retry").count()}
            for job in deliveries
        ],
    }


def phase_matches(state, phase, paths, queue_id):
    finished = phase == "recovered"
    pages = 2 if finished else 1
    coverage = "complete" if finished else "partial"
    jobs = state["deliveries"]
    return (
        state["status"] == ("completed" if finished else "running")
        and state["coverage"] == state["query_coverage"] == coverage
        and state["requests"] == state["pages"] == state["references"] == state["observations"] == pages
        and state["paths"] == paths[:pages]
        and state["position"] == (None if finished else 1)
        and state["pending"] == (not finished)
        and state["waiting_at_gate"] == (phase == "blocked")
        and len(jobs) == 2
        and (jobs[0]["offset"], jobs[0]["status"], jobs[0]["retries"]) == (0, "succeeded", 0)
        and jobs[0]["worker"] is not None
        and jobs[1]["worker"] is not None
        and (jobs[0]["worker"] != jobs[1]["worker"]) == finished
        and jobs[1]["offset"] == 1
        and jobs[1]["status"] == ("succeeded" if finished else "doing")
        and jobs[1]["retries"] == int(finished)
        and (queue_id is None or jobs[1]["id"] == queue_id)
    )


class Command(BaseCommand):
    help = "Prepare, run or observe the isolated inventory restart rehearsal."

    def add_arguments(self, parser):
        parser.add_argument("phase", choices=("seed", "worker", "blocked", "interrupted", "recovered"))
        parser.add_argument("--run-id", type=int)
        parser.add_argument("--queue-id", type=int)
        parser.add_argument("--timeout", type=int, default=45)

    def handle(self, *args, **options):
        if not (
            re.fullmatch(r"vampamax-stage316-[a-f0-9]{12}", os.getenv("INVENTORY_SMOKE_PROJECT", ""))
            and connection.settings_dict["HOST"] == "/var/run/postgresql"
            and not settings.INVENTORY_REAL_ENABLED
        ):
            raise CommandError("Expected the disposable socket-only inventory smoke installation.")
        phase = options["phase"]
        timeout = options["timeout"]
        if timeout <= 0:
            raise CommandError("Expected a positive timeout.")
        if phase == "seed":
            with transaction.atomic():
                if Company.objects.exists():
                    raise CommandError("Expected an empty company catalog.")
                company = Company.objects.create(name="Fictional inventory restart")
                source = company.sources.create(source=Source.GRAYHATWARFARE, enabled=True)
                source.queries.create(kind=CompanyQuery.Kind.LITERAL, original_text="Ficha", enabled=True)
                run = start_search(source.pk)
            return str(run.pk)

        rows = json.loads(FIXTURES.read_text(encoding="utf-8"))["first"]["files"]
        if len(rows) != 2 or rows[0]["fullPath"] == rows[1]["fullPath"]:
            raise CommandError("Expected two distinct fixture references.")
        if phase == "worker":
            with override_settings(INVENTORY_PAGE_READER=fixture_reader(rows, timeout)):
                call_command("procrastinate", "worker")
            return

        if not options["run_id"] or (phase != "blocked" and not options["queue_id"]):
            raise CommandError("Expected the original run ID and, after interruption, the queue ID.")
        deadline = monotonic() + timeout
        paths = [row["fullPath"] for row in rows]
        while True:
            state = snapshot(options["run_id"])
            output = json.dumps(state, ensure_ascii=False, sort_keys=True)
            if phase_matches(state, phase, paths, options["queue_id"]):
                return output
            if monotonic() >= deadline:
                raise CommandError(f"Timed out waiting for {phase}. Last state: {output}")
            sleep(0.25)
