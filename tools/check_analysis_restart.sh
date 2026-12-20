#!/usr/bin/env bash
set -euo pipefail

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
timeout=${VAMPAMAX_SMOKE_TIMEOUT_SECONDS:-45}
[[ $timeout =~ ^[1-9][0-9]*$ ]] || { echo 'Expected a positive smoke timeout.' >&2; exit 1; }
project="vampamax-analysis620-$(python3 -c 'from uuid import uuid4; print(uuid4().hex[:12])')"
scratch=$(mktemp -d "${TMPDIR:-/tmp}/vampamax-analysis620.XXXXXXXX")
scratch=$(cd "$scratch" && pwd -P)
export VAMPAMAX_SECRETS_DIR="$scratch"
export VAMPAMAX_INVENTORY_REAL_ENABLED=0 VAMPAMAX_INVENTORY_APPROVED_SCOPE=''
started=0
compose() {
    docker compose --env-file /dev/null --project-name "$project" \
        -f "$root/compose.yaml" -f "$root/compose.stage2-smoke.yaml" -f "$scratch/analysis.yaml" "$@"
}
fail() { echo "$*" >&2; exit 1; }
verify_config() {
    compose config --format json | python3 -c '
import json, sys
c = json.load(sys.stdin)
assert c["name"] == sys.argv[1]
for service in ("db", "web", "worker"):
    assert c["services"][service]["network_mode"] == "none"
    assert not c["services"][service].get("ports")
for volume in c["volumes"].values():
    assert not volume.get("external") and volume["name"].startswith(sys.argv[1] + "_")
' "$project"
}
cleanup() {
    local result=$?
    trap - EXIT
    set +e
    if (( started )); then
        if verify_config && compose down --volumes --rmi local --timeout 5 \
            && [[ -z $(docker ps -aq --filter "label=com.docker.compose.project=$project") ]] \
            && [[ -z $(docker volume ls -q --filter "label=com.docker.compose.project=$project") ]] \
            && [[ -z $(docker network ls -q --filter "label=com.docker.compose.project=$project") ]] \
            && [[ -z $(docker image ls -q --filter "reference=$project-*") ]]; then
            echo "Verified removal of project $project."
        else
            echo "Could not verify removal of project $project." >&2
            result=1
        fi
    fi
    rm -f "$scratch"/{django_secret_key,postgres_password,credentials_master_key,analysis.yaml} \
        "$scratch/control"/{probe.py,armed,held,contacts}
    rmdir "$scratch/control" "$scratch" || result=1
    exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
verify_container() {
    local id=$1 service=$2
    [[ $id =~ ^[0-9a-f]{64}$ && $(compose ps -q "$service") == "$id" ]] || fail 'Container identity changed.'
    [[ $(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}} {{.HostConfig.NetworkMode}}' "$id") == "$project $service none" ]] || fail 'Unexpected container scope.'
}
observe() { compose run --rm --no-deps -T web python /run/analysis-smoke/probe.py "$@" "$timeout"; }
mkdir -m 0755 "$scratch/control"
for name in armed held contacts; do : > "$scratch/control/$name"; chmod 0666 "$scratch/control/$name"; done
python3 - "$scratch" <<'PY'
from base64 import urlsafe_b64encode
from pathlib import Path
import secrets
import sys
for name in ("django_secret_key", "postgres_password", "credentials_master_key"):
    path = Path(sys.argv[1]) / name
    path.write_bytes(urlsafe_b64encode(secrets.token_bytes(32)) + b"\n")
    path.chmod(0o444)
PY
cat > "$scratch/control/probe.py" <<'PY'
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import json
import os
from pathlib import Path
import sys
from time import monotonic, sleep
from unittest.mock import patch

sys.path.insert(0, "/app")
os.environ["DJANGO_SETTINGS_MODULE"] = "vampamax.settings"
import django
django.setup()
import httpx
from django.db import connection, transaction
from django.test import override_settings
from django.utils import timezone
from procrastinate.contrib.django import app
from procrastinate.contrib.django.models import ProcrastinateEvent, ProcrastinateJob, ProcrastinateWorker
from analysis import workflow
from analysis.models import AnalysisAttempt, Assessment, LedgerAttempt, LedgerMovement, MonthlyBudget
from analysis.pricing import PriceConcept
from analysis.recovery import DELIVERY_TASK_NAME, recover_deliveries
from analysis.test_estimates import rate, workload
from analysis.test_incremental import IncrementalTests, MODEL
from companies.models import Company, Source

CONTROL = Path("/run/analysis-smoke")
ARMED, HELD, CONTACTS = (CONTROL / name for name in ("armed", "held", "contacts"))
TIMEOUT = int(sys.argv[-1])


def identity():
    with connection.cursor() as cursor:
        cursor.execute("""SELECT current_database(), current_user, system_identifier,
            extract(epoch FROM pg_postmaster_start_time()), inet_server_addr() IS NULL,
            current_setting('server_version_num') FROM pg_control_system()""")
        db, user, cluster, started, private, version = cursor.fetchone()
    assert (db, user, private, version) == ("vampamax", "vampamax", True, "180007")
    return f"{db}|{user}|{cluster}|{started}|true|{version}"


def sample(source, at):
    obj = IncrementalTests(methodName="runTest")
    obj.source, obj.company = source, source.company
    obj.priced_at, obj.baseline_at = at, at - timedelta(days=2)
    obj.load = workload(input_token_cap=16000, output_token_cap=1000)
    obj.rates = tuple(replace(rate(concept, amount), model=MODEL,
                              effective_from=at - timedelta(days=1), effective_until=at + timedelta(days=30))
                      for concept, amount in ((PriceConcept.INPUT, "1000"), (PriceConcept.OUTPUT, "2000")))
    obj.calls, obj.factory_calls, obj.denied, obj.unknown_usage = [], [], set(), False
    obj.estimate_transform = lambda estimate: estimate
    return obj


def seed(stage):
    MonthlyBudget.objects.get_or_create(scope="installation", defaults={"limit_usd": Decimal(1000)})
    company = Company.objects.create(name=f"Fictional restart {stage}")
    source = company.sources.create(source=Source.GITHUB, enabled=True)
    obj = sample(source, timezone.now())
    obj.configured_query(source)
    obj.contact = obj.reference("contact")
    obj.observe(obj.contact, at=obj.baseline_at)
    obj.observe(obj.changed())
    attempt = obj.attempt()
    return attempt.pk


def gate(stage, attempt_id):
    expected = f"{stage}:{attempt_id}"
    if ARMED.read_text() != expected:
        return
    HELD.write_text(expected)
    deadline = monotonic() + 4 * TIMEOUT
    while ARMED.read_text() == expected and monotonic() < deadline:
        sleep(.05)
    if ARMED.read_text() == expected:
        raise RuntimeError("Fictional synchronization gate timed out")


def context(*, attempt_id):
    attempt = AnalysisAttempt.objects.select_related("job__member", "job__incremental_version").get(pk=attempt_id)
    obj = sample(attempt.job.target.resource.company_source, attempt.created_at)
    def respond(request, current, target, version):
        with CONTACTS.open("a") as log:
            log.write(f"{attempt_id}\n")
        reply = IncrementalTests.respond(obj, request, current, target, version)
        gate("possible", attempt_id)
        return reply
    obj.respond = respond
    return obj.context(attempt_id=attempt_id)


def run_worker():
    identity()
    reserve, finish = workflow._reserve, workflow._finish
    def before(attempt_id, ctx):
        gate("before", attempt_id)
        return reserve(attempt_id, ctx)
    def after(attempt_id, *args, **kwargs):
        result = finish(attempt_id, *args, **kwargs)
        gate("reconciled", attempt_id)
        return result
    with (override_settings(ANALYSIS_EXECUTION_CONTEXT=context),
          patch.object(workflow, "_reserve", before), patch.object(workflow, "_finish", after),
          patch.object(httpx.HTTPTransport, "handle_request", side_effect=AssertionError("Real network forbidden"))):
        with app.replace_connector(app.connector.get_worker_connector()):
            with app.open():
                app.run_worker(queues=["analysis", "maintenance"], concurrency=2)


def snapshot(attempt_id):
    attempt = AnalysisAttempt.objects.select_related("job__member", "job__incremental_version").get(pk=attempt_id)
    queued = ProcrastinateJob.objects.get(pk=attempt.queue_id)
    assert queued.args == {"attempt_id": attempt_id}
    ledger = LedgerAttempt.objects.filter(work_id=attempt.job_id, attempt_number=attempt.number)
    movements = list(LedgerMovement.objects.filter(attempt__in=ledger).order_by("pk")
                     .values_list("pk", "concept", "kind", "amount_usd"))
    assessments = list(Assessment.objects.filter(resource_id=attempt.job.target.resource_id)
                       .values_list("pk", flat=True))
    return {"attempt": attempt_id, "state": attempt.status, "queue": queued.pk, "queue_state": queued.status,
            "worker": queued.worker_id, "contacts": CONTACTS.read_text().splitlines().count(str(attempt_id)),
            "movements": [[pk, concept, kind, str(amount)] for pk, concept, kind, amount in movements],
            "assessments": assessments, "retry_events": ProcrastinateEvent.objects.filter(
                job_id=queued.pk, type="deferred_for_retry").count()}


def wait_for(probe):
    deadline = monotonic() + TIMEOUT
    while monotonic() < deadline:
        value = probe()
        if value is not None:
            return value
        sleep(.15)
    raise RuntimeError("Timed out waiting for the expected durable analysis state")


def assert_effects(state, stage, recovered):
    calls = 0 if stage == "before" and not recovered else 1
    closed = stage == "reconciled" or stage == "before" and recovered
    assert state["contacts"] == calls
    assert len(state["assessments"]) == int(closed)
    movements = state["movements"]
    assert len(movements) == (6 if closed else 0 if stage == "before" else 2)
    assert sum(Decimal(amount) for _, concept, kind, amount in movements if kind == "charge") == (2 if closed else 0)
    assert sum(Decimal(amount) for _, concept, kind, amount in movements if kind == "reservation") == (18 if calls else 0)
    assert state["retry_events"] == int(stage == "before" and recovered)
    assert state["state"] == ("completed" if closed else "pending" if stage == "before" else "uncertain")


def held(attempt_id, stage):
    if HELD.read_text() != f"{stage}:{attempt_id}":
        return
    state = snapshot(attempt_id)
    if state["queue_state"] != "doing":
        return
    # An independent connection must observe that the live workflow owns its lock.
    attempt = AnalysisAttempt.objects.get(pk=attempt_id)
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))",
                           [f"analysis-resource:{attempt.job.target.resource_id}"])
            assert cursor.fetchone()[0] is False
    assert_effects(state, stage, False)
    return state


def recovered(attempt_id, stage):
    state = snapshot(attempt_id)
    if state["queue_state"] != ("failed" if stage == "possible" else "succeeded"):
        return
    assert_effects(state, stage, True)
    return state


def ticks():
    return ProcrastinateJob.objects.filter(task_name=recover_deliveries.name, status="succeeded").count()


def privacy():
    # Input/request bodies and tokens have no storage in these application or queue rows.
    with connection.cursor() as cursor:
        for table in ("analysis_analysisattempt", "analysis_analysisjob", "analysis_ledgerattempt",
                      "analysis_ledgermovement", "analysis_assessment", "procrastinate_jobs", "procrastinate_events"):
            cursor.execute(f"SELECT row_to_json(row)::text FROM {table} row")
            for (row,) in cursor.fetchall():
                assert "fictional-key" not in row and "Fictional confidential contact sheet" not in row


phase = sys.argv[1]
if phase == "worker":
    run_worker()
elif phase == "identity":
    print(identity())
elif phase == "seed":
    print(seed(sys.argv[2]))
else:
    identity()
    attempt_id, stage = int(sys.argv[2]), sys.argv[3]
    if phase == "held":
        value = wait_for(lambda: held(attempt_id, stage))
    elif phase == "snapshot":
        value = snapshot(attempt_id)
    elif phase in ("recovered", "repeated"):
        if phase == "repeated":
            baseline = ticks()
            wait_for(lambda: True if ticks() >= baseline + 2 else None)
        value = wait_for(lambda: recovered(attempt_id, stage))
        privacy()
    else:
        raise SystemExit("Unknown phase")
    print(json.dumps(value, sort_keys=True))
PY
cat > "$scratch/analysis.yaml" <<YAML
services:
  web:
    volumes:
      - type: bind
        source: "$scratch/control"
        target: /run/analysis-smoke
        read_only: true
  worker:
    command: ["python", "/run/analysis-smoke/probe.py", "worker", "$timeout"]
    volumes:
      - type: bind
        source: "$scratch/control"
        target: /run/analysis-smoke
YAML
verify_config
[[ -z $(docker ps -aq --filter "label=com.docker.compose.project=$project") ]] || fail 'Project already exists.'
[[ -z $(docker volume ls -q --filter "name=^${project}_") ]] || fail 'Project volumes already exist.'
echo "Verifying analysis restart in project $project, network none, disposable PostgreSQL volume."
started=1
compose build web worker
compose up --detach --wait --wait-timeout 60 db
db=$(compose ps -q db)
verify_container "$db" db
[[ $(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql"}}{{.Name}}{{end}}{{end}}' "$db") == "${project}_postgres_data" ]] || fail 'Unexpected database volume.'
[[ $(docker volume inspect -f '{{index .Labels "com.docker.compose.project"}}' "${project}_postgres_data") == "$project" ]] || fail 'Unexpected database volume owner.'
database=$(observe identity)
echo "PostgreSQL: $database"
compose run --rm --no-deps -T web python manage.py migrate --noinput --verbosity 0
for stage in before possible reconciled; do
    attempt=$(observe seed "$stage")
    [[ $attempt =~ ^[1-9][0-9]*$ ]] || fail 'Invalid attempt identity.'
    printf '%s:%s' "$stage" "$attempt" > "$scratch/control/armed"
    : > "$scratch/control/held"
    compose up --detach --no-deps worker
    worker=$(compose ps -q worker)
    verify_container "$worker" worker
    before=$(observe held "$attempt" "$stage")
    echo "$stage before SIGKILL: $before"
    verify_container "$worker" worker
    verify_container "$db" db
    docker kill --signal SIGKILL "$worker" >/dev/null
    [[ $(docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' "$worker") == 'exited 137' ]] || fail 'Worker did not exit with SIGKILL.'
    interrupted=$(observe snapshot "$attempt" "$stage")
    [[ $interrupted == "$before" ]] || fail 'Durable state changed while worker was stopped.'
    : > "$scratch/control/armed"
    old_start=$(docker inspect -f '{{.State.StartedAt}}' "$worker")
    docker start "$worker" >/dev/null
    verify_container "$worker" worker
    [[ $(docker inspect -f '{{.State.StartedAt}}' "$worker") != "$old_start" ]] || fail 'Worker did not restart.'
    after=$(observe recovered "$attempt" "$stage")
    echo "$stage after restart: $after"
    repeated=$(observe repeated "$attempt" "$stage")
    [[ $repeated == "$after" ]] || fail 'Repeated recovery changed the durable state.'
    [[ $(observe identity) == "$database" ]] || fail 'PostgreSQL identity changed.'
    docker logs "$worker" 2>&1 | python3 -c '
import sys
logs = sys.stdin.buffer.read()
assert b"fictional-key" not in logs and b"Fictional confidential contact sheet" not in logs
'
    compose stop --timeout 5 worker
    echo "Verified $stage: original attempt/queue retained; contacts, movements and assessments stable over two further recovery ticks."
done
echo 'Analysis restart rehearsal passed (three real SIGKILL/restart cycles).'
