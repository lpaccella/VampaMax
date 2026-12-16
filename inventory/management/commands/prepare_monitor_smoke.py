"""Seed fictional monitors and run or inspect their socket-only restart rehearsal."""

import json
import os
import re
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from time import monotonic, sleep
from unittest.mock import patch

import httpx
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.test import override_settings
from procrastinate.contrib.django.models import ProcrastinateEvent, ProcrastinateJob

from companies.credentials import encrypt_credential
from companies.models import Company, CompanySource, CompanySourceCredential, Source
from inventory import tasks
from inventory.connectors import grayhatwarfare
from inventory.models import MetadataAccount, SearchRun

FIXTURES = settings.BASE_DIR / "inventory/fixtures/monitor_cycles.json"
CONTROL = Path("/run/monitor-smoke")
SLEEP_QUERY = "SELECT pg_sleep(%s) /* monitor smoke: Bruma page two */"
IDENTITY_SQL = (
    "SELECT current_database(), current_user, system_identifier, "
    "extract(epoch FROM pg_postmaster_start_time()), inet_server_addr() IS NULL, "
    "current_setting('server_version_num') FROM pg_control_system()"
)

JANUARY = datetime(2027, 1, 31, 9, tzinfo=UTC)
FEBRUARY = datetime(2027, 2, 28, 9, tzinfo=UTC)
MARCH = datetime(2027, 3, 31, 9, tzinfo=UTC)
ORLA_BEFORE = datetime(2027, 2, 27, 15, tzinfo=UTC)
ORLA_AFTER = datetime(2027, 2, 28, 15, tzinfo=UTC)
ORLA_NEXT = datetime(2027, 3, 1, 15, tzinfo=UTC)


def fixture_token(key):
    return f"fictitious-monitor-smoke-{key}"


@transaction.atomic
def seed_catalog(fixtures, *, web):
    if Company.objects.exists():
        raise CommandError("Expected an empty company catalog in the disposable database.")

    records = {}
    for key, fixture in fixtures.items():
        first_due = datetime.fromisoformat(fixture["first_due_at"])
        company = Company.objects.create(
            name=fixture["name"], time_zone="UTC", monitoring_interval=fixture["interval"],
            monitor_active=not web, monitor_next_due_at=None if web else first_due,
            monitor_anchor_day=None if web else first_due.day,
            monitor_anchor_time=None if web else first_due.time(),
        )
        source = company.sources.create(source=Source.GRAYHATWARFARE, enabled=True)
        query = source.queries.create(kind="literal", original_text=fixture["original_query"], enabled=True)
        CompanySourceCredential.objects.create(
            company_source=source, ciphertext=encrypt_credential(fixture_token(key)),
        )
        MetadataAccount.objects.create(provider=source.source, alias=fixture["account_alias"], monthly_limit=32)
        records[key] = {"company": company.pk, "source": source.pk, "query": query.pk, "active": not web}
    return records


def fixture_scopes(fixtures):
    scopes = {}
    for key, fixture in fixtures.items():
        source = CompanySource.objects.get(company__name=fixture["name"], source=Source.GRAYHATWARFARE)
        query = source.queries.get(kind="literal", original_text=fixture["original_query"], enabled=True)
        credential = CompanySourceCredential.objects.get(company_source=source)
        scopes[key] = {
            "company_id": source.company_id, "company_query_id": query.pk,
            "credential_sha256": sha256(credential.ciphertext).hexdigest(),
            "account_alias": fixture["account_alias"], "effective_query": fixture["effective_query"],
            "bucket_filter": fixture["bucket_filter"], "storage_type": "aws", "bucket": fixture["bucket"],
            "path": f"Public/{fixture['effective_query']}", "page_limit": fixture["page_limit"],
            "max_offset": 1, "max_requests": 4,
        }
    return scopes


def use_fixture_reader(fixtures, scopes, timeout):
    read_page = grayhatwarfare.read_page
    keys = {fixture["effective_query"]: key for key, fixture in fixtures.items()}

    def read(request, *, token, limit, buckets, expected_storage):
        key = keys.get(request.effective_query)
        if key is None:
            raise RuntimeError("The scheduled query is outside the fictional catalog.")
        scope = scopes[key]
        if (
            request.source_id != Source.GRAYHATWARFARE
            or token != fixture_token(key)
            or (limit, buckets) != (scope["page_limit"], scope["bucket_filter"])
            or (expected_storage.storage_type, expected_storage.bucket, expected_storage.path)
            != (scope["storage_type"], scope["bucket"], scope["path"])
        ):
            raise RuntimeError("Unexpected scope for the fictional metadata read.")

        run = SearchRun.objects.get(
            company_source__company_id=scope["company_id"], company_source__source=request.source_id,
            origin="scheduled", status="running",
        )
        cycle = run.monitor_participation.cycle
        first = not cycle.company.monitor_cycles.filter(due_at__lt=cycle.due_at).exists()
        if first:
            page = "baseline"
        elif key == "bruma":
            page = {0: "first", 1: "last"}[request.position]
        else:
            page = "updated"
        payload = fixtures[key]["pages"][page]

        def respond(http_request):
            if (
                (http_request.method, http_request.url.host, http_request.url.path)
                != ("GET", "buckets.grayhatwarfare.com", "/api/v2/files")
                or dict(http_request.url.params) != {
                    "keywords": scope["effective_query"], "buckets": buckets,
                    "start": str(request.position), "limit": str(limit),
                }
                or http_request.headers.get("Authorization") != f"Bearer {fixture_token(key)}"
            ):
                raise RuntimeError("Unexpected request at the fictional HTTP transport.")

            if key == "bruma" and page == "last" and (CONTROL / "hold").exists():
                # This wait runs after the cursor and the request reservation commit.
                with connection.cursor() as cursor:
                    cursor.execute(SLEEP_QUERY, [2 * timeout + 30])
                raise RuntimeError("The page-two gate expired before interruption.")
            return httpx.Response(200, json=payload)

        # The production scope checks the credential and query. The fictional
        # transport models a folder of objects for the multi-page smoke data.
        if any(
            row["type"] != scope["storage_type"] or row["bucket"] != scope["bucket"]
            or not row["fullPath"].startswith("Public/") for row in payload["files"]
        ):
            raise RuntimeError("Fictional page escaped the fixture folder.")
        return read_page(request, token=token, limit=limit, buckets=buckets, transport=httpx.MockTransport(respond))

    return read


def calendar_clock():
    controlled = datetime.fromisoformat((CONTROL / "clock").read_text(encoding="ascii").strip())
    if controlled.utcoffset() is None:
        raise ValueError("The monitor smoke calendar clock requires a UTC offset.")
    return controlled.astimezone(UTC)


def run_worker(fixtures, timeout, *, web):
    # Docker's Linux VM can supply inert tunnel devices even with network mode none.
    if any(
        flags.parent.name != "lo" and int(flags.read_text(encoding="ascii"), 16) & 1
        for flags in Path("/sys/class/net").glob("*/flags")
    ):
        raise CommandError("Run the fictional worker with network mode none.")
    if not web:
        calendar_clock()

    scopes = fixture_scopes(fixtures)
    claim_due_cycles = tasks.claim_due_cycles

    def claim(*, clock, batch_size):
        return claim_due_cycles(clock=clock if web else calendar_clock, batch_size=batch_size)

    with (
        patch.object(httpx.HTTPTransport, "handle_request", side_effect=RuntimeError("External HTTP is disabled.")),
        patch.object(grayhatwarfare, "read_page", new=use_fixture_reader(fixtures, scopes, timeout)),
        patch.object(tasks, "claim_due_cycles", new=claim),
        # Use the scheduled metadata gate only inside this offline fixture worker.
        override_settings(INVENTORY_REAL_ENABLED=True, INVENTORY_APPROVED_SCOPE=json.dumps(list(scopes.values()))),
    ):
        call_command("procrastinate", "worker", "--concurrency", "2")


def database_identity():
    with connection.cursor() as cursor:
        cursor.execute(IDENTITY_SQL)
        identity = cursor.fetchone()
    if identity[:2] != ("vampamax", "vampamax") or not identity[4] or not identity[5].startswith("18"):
        raise CommandError("Expected the disposable PostgreSQL 18 database over its Unix socket.")
    return "|".join(str(value).lower() for value in identity)


def delivery_snapshot(run_id):
    jobs = ProcrastinateJob.objects.filter(
        task_name=tasks.run_search_page.name, args__search_run_id=run_id,
    ).order_by("pk")
    return [
        {
            "id": job.pk, "query": job.args["query_id"], "offset": job.args["expected_position"],
            "expected_requests": job.args["expected_request_count"], "status": job.status,
            "worker": job.worker_id, "attempts": job.attempts,
            "retries": ProcrastinateEvent.objects.filter(job_id=job.pk, type="deferred_for_retry").count(),
            "starts": ProcrastinateEvent.objects.filter(job_id=job.pk, type="started").count(),
        }
        for job in jobs
    ]


def cycle_snapshot(source, due):
    cycle = source.company.monitor_cycles.filter(due_at=due).first()
    if cycle is None:
        return None
    participation = cycle.participations.get(company_source=source)
    run = participation.search_run
    state = {"cycle": cycle.pk, "participation": participation.pk, "due_at": due.isoformat(), "run": None}
    if run is None:
        return state
    query = run.queries.get()
    observations = query.observations.select_related("resource", "provenance").order_by("name")
    state.update({
        "run": run.pk, "query": query.pk, "source": run.company_source_id, "origin": run.origin,
        "participation_status": participation.status, "configured_query": query.company_query_id,
        "literal": [query.kind, query.original_text, query.effective_query],
        "status": run.status, "coverage": run.coverage, "query_coverage": query.coverage,
        "cursor": query.position, "pages": query.pages_processed, "references": query.reference_count,
        "requests": run.request_count, "scope": query.scope_fingerprint,
        "comparison": query.absence_comparison, "comparison_query": query.comparison_query_id,
        "observations": [
            {
                "id": observed.pk, "resource": observed.resource_id, "name": observed.name,
                "path": observed.resource.path, "provider_id": observed.provenance.provider_id,
                "bucket_id": observed.provenance.provider_bucket_id, "url": observed.provenance.url,
            }
            for observed in observations
        ],
        "events": list(run.resource_changes.order_by("observation__name").values_list(
            "id", "observation_id", "kind", "previous_observation_id",
        )),
        "absences": list(query.absences.order_by("pk").values_list("id", "previous_observation_id")),
        "jobs": delivery_snapshot(run.pk),
    })
    return state


@transaction.atomic
def snapshot(fixtures):
    with connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        cursor.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
            "AND wait_event = 'PgSleep' AND query LIKE %s", ["%/* monitor smoke: Bruma page two */%"],
        )
        gates = cursor.fetchone()[0]
    sources = {
        key: CompanySource.objects.select_related("company").get(
            company__name=fixture["name"], source=Source.GRAYHATWARFARE,
        )
        for key, fixture in fixtures.items()
    }
    bruma, orla = sources["bruma"], sources["orla"]
    return {
        "gates": gates,
        "ticks": ProcrastinateJob.objects.filter(task_name=tasks.monitor_tick.name, status="succeeded").count(),
        "companies": {
            key: {
                "id": source.company_id, "source": source.pk, "query": source.queries.get().pk,
                "active": source.company.monitor_active,
                "next_due": source.company.monitor_next_due_at.isoformat(),
                "cycles": source.company.monitor_cycles.count(), "runs": source.search_runs.count(),
                "resources": source.resources.count(),
            }
            for key, source in sources.items()
        },
        "bruma_baseline": cycle_snapshot(bruma, JANUARY),
        "bruma": cycle_snapshot(bruma, FEBRUARY),
        "orla_before": cycle_snapshot(orla, ORLA_BEFORE),
        "orla_after": cycle_snapshot(orla, ORLA_AFTER),
    }


def evidence_matches(run, rows, kinds, previous):
    expected_rows = sorted(
        (row["filename"], row["fullPath"], row["id"], row["bucketId"], row["url"]) for row in rows
    )
    observations = run["observations"]
    if [
        (row["name"], row["path"], row["provider_id"], row["bucket_id"], row["url"]) for row in observations
    ] != expected_rows or len({row["resource"] for row in observations}) != len(rows):
        return False

    events = run["events"]
    return [
        (observation_id, kind, prior_id) for _, observation_id, kind, prior_id in events
    ] == [
        (row["id"], kinds[row["name"]], previous.get(row["name"])) for row in observations
    ]


def delivery_matches(job, run, offset, expected_requests, *, finished, retried=False):
    return (
        job["query"] == run["query"] and job["offset"] == offset
        and job["expected_requests"] == expected_requests and job["worker"] is not None
        and job["status"] == ("succeeded" if finished else "doing")
        and job["attempts"] == (2 if retried else int(finished))
        and job["retries"] == int(retried) and job["starts"] == 1 + int(retried)
    )


def run_matches(run, company, fixture, rows, kinds, *, previous=None, final=True, requests=1, pages=1):
    if not run or not run["run"]:
        return False
    expected_jobs = 1 if final and pages == 1 else 2
    return (
        (run["source"], run["configured_query"], run["origin"], run["participation_status"])
        == (company["source"], company["query"], "scheduled", "started")
        and run["literal"] == ["literal", fixture["original_query"], fixture["effective_query"]]
        and (run["status"], run["coverage"], run["query_coverage"], run["cursor"])
        == (("completed", "complete", "complete", None) if final else ("running", "partial", "partial", 1))
        and (run["requests"], run["pages"], run["references"]) == (requests, pages, len(rows))
        and bool(run["scope"]) and len(run["jobs"]) == expected_jobs
        and delivery_matches(run["jobs"][0], run, 0, 0, finished=True)
        and evidence_matches(run, rows, kinds, previous or {})
    )


def phase_matches(state, fixtures, phase, before):
    bruma, orla = state["companies"]["bruma"], state["companies"]["orla"]
    bruma_pages, orla_pages = fixtures["bruma"]["pages"], fixtures["orla"]["pages"]
    baseline, orla_before = state["bruma_baseline"], state["orla_before"]
    if not (
        state["ticks"] and bruma["active"] and orla["active"]
        and run_matches(
            baseline, bruma, fixtures["bruma"], bruma_pages["baseline"]["files"], {"Ficha-17.txt": "baseline"},
        )
        and run_matches(
            orla_before, orla, fixtures["orla"], orla_pages["baseline"]["files"],
            {"Contacto.txt": "baseline", "Horarios.txt": "baseline"},
        )
        and all(run["comparison"] == "no_baseline" and not run["absences"] for run in (baseline, orla_before))
    ):
        return False
    if phase == "baseline":
        return (
            state["bruma"] is None and state["orla_after"] is None and not state["gates"]
            and (bruma["cycles"], bruma["runs"], bruma["resources"], bruma["next_due"])
            == (1, 1, 1, FEBRUARY.isoformat())
            and (orla["cycles"], orla["runs"], orla["resources"], orla["next_due"])
            == (1, 1, 2, ORLA_AFTER.isoformat())
        )

    recovered = phase == "recovered"
    current = state["bruma"]
    expected_rows = bruma_pages["first"]["files"] + (bruma_pages["last"]["files"] if recovered else [])
    if not (
        state["gates"] == int(phase == "blocked") and bruma["next_due"] == MARCH.isoformat()
        and (bruma["cycles"], bruma["runs"], bruma["resources"]) == (2, 2, 3 if recovered else 2)
        and (orla["cycles"], orla["runs"], orla["resources"], orla["next_due"])
        == ((2, 2, 3, ORLA_NEXT.isoformat()) if recovered else (1, 1, 2, ORLA_AFTER.isoformat()))
        and run_matches(
            current, bruma, fixtures["bruma"], expected_rows, {"Ficha-21.txt": "new", "Ficha-22.txt": "new"},
            final=recovered, requests=3 if recovered else 2, pages=2 if recovered else 1,
        )
        and delivery_matches(current["jobs"][1], current, 1, 1, finished=recovered, retried=recovered)
        and current["scope"] == baseline["scope"]
    ):
        return False

    if before is not None:
        original = before["bruma"]
        if not (
            baseline == before["bruma_baseline"] and orla_before == before["orla_before"]
            and all(current[key] == original[key] for key in ("cycle", "participation", "run", "query", "due_at"))
            and current["observations"][0] == original["observations"][0]
            and current["events"][0] == original["events"][0]
            and current["jobs"][0] == original["jobs"][0]
            and current["jobs"][1]["id"] == original["jobs"][1]["id"]
            and (current["jobs"][1]["worker"] != original["jobs"][1]["worker"]) == recovered
        ):
            return False

    if not recovered:
        return (
            current["comparison"] == "pending" and current["comparison_query"] is None
            and not current["absences"] and state["orla_after"] is None
        )

    orla_after = state["orla_after"]
    prior_orla = {row["name"]: row["id"] for row in orla_before["observations"]}
    return (
        current["comparison"] == "comparable" and current["comparison_query"] == baseline["query"]
        and [prior_id for _, prior_id in current["absences"]] == [baseline["observations"][0]["id"]]
        and run_matches(
            orla_after, orla, fixtures["orla"], orla_pages["updated"]["files"],
            {"Contacto.txt": "relevant_change", "Horarios.txt": "repeat", "Visitas.txt": "new"},
            previous=prior_orla,
        )
        and orla_after["comparison"] == "comparable" and orla_after["comparison_query"] == orla_before["query"]
        and not orla_after["absences"] and orla_after["jobs"][0]["worker"] == current["jobs"][1]["worker"]
    )


class Command(BaseCommand):
    help = "Prepare isolated monitor fixtures, run their worker or observe the restart in PostgreSQL."

    def add_arguments(self, parser):
        parser.add_argument(
            "phase", choices=("seed", "identity", "worker", "baseline", "blocked", "interrupted", "recovered"),
        )
        parser.add_argument("--web", action="store_true", help=(
            "Seed inactive monitors for browser setup, or run the fictional worker on the real calendar clock."
        ))
        parser.add_argument("--timeout", type=int, default=45)
        parser.add_argument("--before", help="Path to the JSON receipt captured before SIGKILL.")

    def handle(self, *args, **options):
        if not (
            re.fullmatch(r"vampamax-stage41[56]-[a-f0-9]{12}", os.getenv("MONITOR_SMOKE_PROJECT", ""))
            and connection.settings_dict["HOST"] == "/var/run/postgresql"
            and not settings.INVENTORY_REAL_ENABLED and not settings.INVENTORY_APPROVED_SCOPE
        ):
            raise CommandError("Expected an isolated monitor smoke project with external reads disabled.")
        identity = database_identity()
        phase = options["phase"]
        if phase == "identity":
            return identity

        fixtures = json.loads(FIXTURES.read_text(encoding="utf-8"))
        timeout = options["timeout"]
        if timeout <= 0:
            raise CommandError("Expected a positive timeout.")
        if phase == "seed":
            return json.dumps(seed_catalog(fixtures, web=options["web"]), sort_keys=True)
        if phase == "worker":
            run_worker(fixtures, timeout, web=options["web"])
            return None

        before = None
        if phase in ("interrupted", "recovered"):
            if not options["before"]:
                raise CommandError("Provide the PostgreSQL receipt captured before SIGKILL.")
            before = json.loads(Path(options["before"]).read_text(encoding="utf-8"))
        deadline = monotonic() + timeout
        while True:
            state = snapshot(fixtures)
            # Round-trip tuples to lists so comparisons with the saved receipt are exact.
            output = json.dumps(state, ensure_ascii=False, sort_keys=True)
            if phase_matches(json.loads(output), fixtures, phase, before):
                return output
            if monotonic() >= deadline:
                raise CommandError(f"Timed out waiting for {phase}. Last PostgreSQL state: {output}")
            sleep(0.25)
