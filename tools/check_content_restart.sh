#!/usr/bin/env bash
set -euo pipefail

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
timeout=${VAMPAMAX_SMOKE_TIMEOUT_SECONDS:-45}
[[ $timeout =~ ^[1-9][0-9]*$ ]] || { echo 'Expected a positive smoke timeout.' >&2; exit 1; }
project="vampamax-content517-$(python3 -c 'from uuid import uuid4; print(uuid4().hex[:12])')"
scratch=$(mktemp -d "${TMPDIR:-/tmp}/vampamax-content517.XXXXXXXX")
scratch=$(cd "$scratch" && pwd -P)
export VAMPAMAX_SECRETS_DIR="$scratch"
export VAMPAMAX_INVENTORY_REAL_ENABLED=0 VAMPAMAX_INVENTORY_APPROVED_SCOPE=''
project_in_use=0
phase=provisioning

compose() {
    docker compose --env-file /dev/null --project-name "$project" --profile processor \
        -f "$root/compose.yaml" -f "$root/compose.stage2-smoke.yaml" -f "$scratch/content.yaml" "$@"
}

cleanup() {
    local result=$?
    trap - EXIT
    set +e
    if (( result != 0 )); then
        printf 'Project %s failed during %s.\n' "$project" "$phase" >&2
        if (( project_in_use )); then compose ps --all >&2; fi
    fi
    if (( project_in_use )); then
        if compose down --volumes --rmi local --timeout 5 \
            && [[ -z $(docker ps -aq --filter "label=com.docker.compose.project=$project") ]] \
            && [[ -z $(docker volume ls -q --filter "label=com.docker.compose.project=$project") ]] \
            && [[ -z $(docker network ls -q --filter "label=com.docker.compose.project=$project") ]] \
            && [[ -z $(docker image ls -q --filter "reference=$project-*") ]]; then
            printf 'Verified removal of project %s containers, volumes, networks and images.\n' "$project"
        else
            printf 'Could not verify removal of project %s.\n' "$project" >&2
            result=1
        fi
    fi
    if ! rm -f "$scratch"/{django_secret_key,postgres_password,credentials_master_key,content.yaml,held_ocr.py} \
        "$scratch/control"/{probe.py,contacts} || ! rmdir "$scratch/control" "$scratch"; then
        printf 'Could not remove scratch files in %s.\n' "$scratch" >&2
        result=1
    fi
    exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
fail() { echo "$*" >&2; exit 1; }

verify_container() {
    local id=$1 service=$2 labels
    [[ $id =~ ^[0-9a-f]{64}$ && $(compose ps -q "$service") == "$id" ]] \
        || fail "Container identity changed for $service."
    labels=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}} {{.HostConfig.NetworkMode}}' "$id")
    [[ $labels == "$project $service none" ]] || fail "Unexpected container or network for $service."
}

verify_volume() {
    local id=$1 destination=$2 name=${project}_$3 mount
    mount=$(docker inspect -f "{{range .Mounts}}{{if eq .Destination \"$destination\"}}{{.Type}} {{.Name}}{{end}}{{end}}" "$id")
    [[ $mount == "volume $name" ]] || fail "Unexpected mount for $destination."
    [[ $(docker volume inspect -f '{{index .Labels "com.docker.compose.project"}}' "$name") == "$project" ]] \
        || fail "Volume $name belongs to a different project."
}

observe() {
    compose run --rm --no-deps -T web python /run/content-smoke/probe.py "$@" "$timeout"
}

artifact_probe() {
    local mode=$1 end=$((SECONDS + timeout))
    while (( SECONDS < end )); do
        if docker exec -i "$processor" python -I - "$mode" "$attempt" <<'PY'
from pathlib import Path
import json
import sys
from uuid import UUID

mode, attempt = sys.argv[1:]
identity = UUID(int=int(attempt)).hex
paths = list(Path("/tmp").glob(f"{identity}-*"))
lease = Path(f"/run/handoff/{identity}.active")
if mode == "clean":
    if paths or lease.exists() or not Path("/run/handoff/receive.sock").is_socket():
        raise SystemExit(1)
    print(json.dumps({"attempt": int(attempt), "work_directories": 0, "active_lease": False}))
else:
    if len(paths) != 1 or not lease.is_file() or not (paths[0] / "held").is_file():
        raise SystemExit(1)
    work, = paths
    raster, = work.glob("ocr-*/raster.pgm")
    text = (work / "recognized.txt").read_text()
    assert "orchid" in text.casefold()
    assert (work / "input").read_bytes().startswith(b"%PDF-")
    assert raster.stat().st_size > 0
    print(json.dumps({"attempt": int(attempt), "input_bytes": (work / "input").stat().st_size,
                      "raster_bytes": raster.stat().st_size, "text_bytes": len(text.encode())}))
PY
        then return; fi
        sleep 0.2
    done
    fail "Timed out checking processor artifacts for attempt $attempt ($mode)."
}

[[ -z $(docker ps -aq --filter "label=com.docker.compose.project=$project") ]] || fail 'Project already has containers.'
[[ -z $(docker volume ls -q --filter "label=com.docker.compose.project=$project") ]] || fail 'Project already has volumes.'
mkdir -m 0755 "$scratch/control"
: > "$scratch/control/contacts"
chmod 0666 "$scratch/control/contacts"
python3 - "$scratch" <<'PY'
from base64 import urlsafe_b64encode
from pathlib import Path
import secrets
import sys

directory = Path(sys.argv[1])
for name in ("django_secret_key", "postgres_password", "credentials_master_key"):
    path = directory / name
    path.write_bytes(urlsafe_b64encode(secrets.token_bytes(32)) + b"\n")
    path.chmod(0o444)
PY

# Use the shipped OCR implementation and pause only after it has produced text.
# This copy adds a gate inside the disposable processor's attempt directory.
cp "$root/processor/ocr.py" "$scratch/held_ocr.py"
cat >> "$scratch/held_ocr.py" <<'PY'


from tempfile import gettempdir
from time import sleep

_recognize_sample = _recognize


def _recognize(output, *, deadline):
    text, quality = _recognize_sample(output, deadline=deadline)
    if text:
        work = Path(gettempdir())
        (work / "recognized.txt").write_text(text)
        (work / "held").touch()
        while monotonic() < deadline:
            sleep(0.05)
        raise _OcrError("timeout")
    return text, quality
PY
chmod 0444 "$scratch/held_ocr.py"

cat > "$scratch/control/probe.py" <<'PY'
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import sys
from time import monotonic, sleep
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, "/app")
os.environ["DJANGO_SETTINGS_MODULE"] = "vampamax.settings"

import django

django.setup()

from django.db import connection
from procrastinate.contrib.django import app
from procrastinate.contrib.django.models import ProcrastinateEvent, ProcrastinateJob

from content.downloads import transfer_record
from content.models import ContentRequest, DownloadAttempt, DownloadHop, PageDecision, PermissionEvent
from content.recovery import DELIVERY_TASK_NAME, recover_deliveries
from content.services import decide_content_permission, request_content
from content.test_requests import inventory_sample
from content.test_workflow import FIXTURES, LocalBody


CONTACTS = Path("/run/content-smoke/contacts")
URL = "https://documents.example/guide.pdf"
JOBS = ProcrastinateJob.objects.filter(task_name=DELIVERY_TASK_NAME)


def assert_database():
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT current_database(), current_user, system_identifier,
                   extract(epoch FROM pg_postmaster_start_time()),
                   inet_server_addr() IS NULL, current_setting('server_version_num')
            FROM pg_control_system()
        """)
        db, user, identity, started, private, version = cursor.fetchone()
    assert (db, user, private, version) == ("vampamax", "vampamax", True, "180007")
    return f"{db}|{user}|{identity}|{started}|true|{version}"


def seed():
    company, resource, (provenance,) = inventory_sample("Fictional Restart Juniper", [URL])
    request = request_content(company=company, resource=resource, provenance=provenance, reason="Review the guide.")
    grant = decide_content_permission(
        company_id=company.pk, request_id=request.pk, action="once", decision_id=uuid4(),
    )
    job = JOBS.get()
    return {"request": request.pk, "attempt": request.downloads.get().pk, "grant": grant.pk, "queue": job.pk}


def count_contact(stage):
    with CONTACTS.open("a") as log:
        log.write(f"{stage}\n")


@asynccontextmanager
async def simulated_download(url, *, authorize_contact, deadline):
    assert url == URL
    count_contact("open")
    assert await authorize_contact(url)
    count_contact("contact")
    yield LocalBody((FIXTURES / "mixed.pdf").read_bytes())


def run_worker():
    assert_database()
    with patch("content.downloads.open_download", simulated_download):
        with app.replace_connector(app.connector.get_worker_connector()):
            with app.open():
                app.run_worker(queues=["content", "maintenance"], concurrency=2)


def ticks():
    return ProcrastinateJob.objects.filter(task_name=recover_deliveries.name, status="succeeded").count()


def wait_for(probe, timeout):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        result = probe()
        if result is not None:
            return result
        sleep(0.15)
    raise RuntimeError("Timed out waiting for the expected durable recovery state")


def snapshot(recovered):
    item = ContentRequest.objects.get()
    attempts = list(item.downloads.order_by("pk"))
    original = attempts[0]
    jobs = list(JOBS.order_by("pk"))
    first = jobs[0]
    assert first.args == {"attempt_id": original.pk}
    grant = item.permission_events.get(action=PermissionEvent.Action.ONCE)
    use = grant.effects.get(action=PermissionEvent.Action.USE)
    hop = original.hops.get()
    assert hop.access_id == use.pk and hop.status_code == 200 and item.provenance.url == URL
    assert CONTACTS.read_text().splitlines() == ["open", "contact"]
    assert item.permission_events.count() == 2 and not PageDecision.objects.exists()
    evidence = {"request": item.pk, "provenance": item.provenance_id, "grant": grant.pk, "use": use.pk,
                "original": original.pk, "original_state": original.state, "original_queue": first.pk,
                "original_worker": first.worker_id, "original_queue_state": first.status,
                "original_hop": hop.pk, "contacts": 1}
    if not recovered:
        assert len(attempts) == len(jobs) == 1
        assert original.state == "running" and first.status == "doing"
        return evidence
    assert len(attempts) == len(jobs) == 2
    retry = attempts[1]
    retry_job = jobs[1]
    retry_hop = retry.hops.get()
    original_result = transfer_record(original)["workflow"]
    assert original.state == "failed" and original_result == {
        "cause": "interrupted", "coverage": None, "retry_attempt_id": retry.pk,
    }
    assert retry.state == "waiting" and transfer_record(retry) is None
    assert retry_job.args == {"attempt_id": retry.pk} and retry_job.status == first.status == "succeeded"
    assert retry_hop.access_id is retry_hop.status_code is None and retry_hop.url_digest == hop.url_digest
    assert first.worker_id == retry_job.worker_id != int(sys.argv[2])
    evidence.update({"original_cause": "interrupted", "retry": retry.pk, "retry_state": retry.state,
                     "retry_queue": retry_job.pk, "retry_worker": retry_job.worker_id,
                     "retry_hop": retry_hop.pk, "retry_contacts": 0})
    return evidence


def assert_no_content():
    models = (ContentRequest, DownloadAttempt, DownloadHop, PageDecision, PermissionEvent,
              ProcrastinateJob, ProcrastinateEvent)
    with connection.cursor() as cursor:
        for model in models:
            table = connection.ops.quote_name(model._meta.db_table)
            cursor.execute(f"SELECT row_to_json(row)::text FROM {table} AS row")
            for (row,) in cursor.fetchall():
                for text in ("Native Juniper", "Fictional Orchid", "%PDF-"):
                    assert text.casefold() not in row.casefold()
                    assert text.encode().hex() not in row.casefold()


def recovered_state():
    if JOBS.filter(status="succeeded").count() == 2:
        assert_no_content()
        return snapshot(recovered=True)


phase, *_, timeout = sys.argv[1:]
timeout = int(timeout)
if phase == "worker":
    run_worker()
elif phase == "identity":
    print(assert_database())
elif phase == "seed":
    assert_database()
    print(json.dumps(seed()))
elif phase in ("before", "interrupted"):
    assert_database()
    if phase == "before":
        baseline = ticks()
        wait_for(lambda: True if ticks() > baseline else None, timeout)
    print(json.dumps(snapshot(recovered=False)))
elif phase in ("recovered", "repeated"):
    assert_database()
    if phase == "repeated":
        baseline = ticks()
        wait_for(lambda: True if ticks() >= baseline + 2 else None, timeout)
    print(json.dumps(wait_for(recovered_state, timeout)))
else:
    raise SystemExit("Unknown phase")
PY

cat > "$scratch/content.yaml" <<YAML
services:
  web:
    volumes:
      - type: bind
        source: "$scratch/control"
        target: /run/content-smoke
        read_only: true
  worker:
    command: ["python", "/run/content-smoke/probe.py", "worker", "$timeout"]
    volumes:
      - type: bind
        source: "$scratch/control"
        target: /run/content-smoke
  processor-a:
    volumes:
      - type: bind
        source: "$scratch/held_ocr.py"
        target: /opt/processor/processor/ocr.py
        read_only: true
YAML

printf 'Project %s. Network mode none. Volumes %s_postgres_data, %s_postgres_socket and %s_handoff_a.\n' \
    "$project" "$project" "$project" "$project"
project_in_use=1
compose build web worker processor-a
compose up --detach --wait --wait-timeout 60 db
db=$(compose ps -q db)
verify_container "$db" db
verify_volume "$db" /var/lib/postgresql postgres_data
verify_volume "$db" /var/run/postgresql postgres_socket
database=$(observe identity)
printf 'PostgreSQL: %s\n' "$database"
compose run --rm --no-deps -T web python manage.py migrate --noinput --verbosity 0
seeded=$(observe seed)
printf 'Seed: %s\n' "$seeded"
attempt=$(python3 -c 'import json, sys; print(json.load(sys.stdin)["attempt"])' <<< "$seeded")
compose up --detach --no-deps processor-a worker
processor=$(compose ps -q processor-a)
worker=$(compose ps -q worker)
verify_container "$processor" processor-a
verify_container "$worker" worker
verify_volume "$processor" /run/handoff handoff_a
verify_volume "$worker" /run/processor-a handoff_a
verify_volume "$worker" /var/run/postgresql postgres_socket
[[ -n $(docker inspect -f '{{index .HostConfig.Tmpfs "/tmp"}}' "$processor") ]] || fail 'Processor /tmp is not tmpfs.'
[[ -n $(docker inspect -f '{{index .HostConfig.Tmpfs "/tmp"}}' "$worker") ]] || fail 'Worker /tmp is not tmpfs.'
started=$(docker inspect -f '{{.State.StartedAt}}' "$worker")

phase='waiting for held extraction'
artifact_probe held
before=$(observe before)
printf 'Before SIGKILL, after another maintenance tick: %s\n' "$before"
old_worker=$(python3 -c 'import json, sys; print(json.load(sys.stdin)["original_worker"])' <<< "$before")
artifact_probe held

phase='interrupting the verified worker and checking cleanup'
verify_container "$worker" worker
verify_container "$db" db
verify_container "$processor" processor-a
printf 'Verified worker %s, processor %s and PostgreSQL container %s. Sending SIGKILL only to the worker.\n' \
    "$worker" "$processor" "$db"
docker kill --signal SIGKILL "$worker" >/dev/null
[[ $(docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' "$worker") == 'exited 137' ]] \
    || fail 'The verified worker did not exit with SIGKILL.'
interrupted=$(observe interrupted)
[[ $interrupted == "$before" ]] || fail 'The interrupted database state changed before restart.'
printf 'After SIGKILL (exit 137): %s\n' "$interrupted"
artifact_probe clean

phase='waiting for automatic recovery after restart'
docker start "$worker" >/dev/null
verify_container "$worker" worker
[[ $(docker inspect -f '{{.State.StartedAt}}' "$worker") != "$started" ]] || fail 'Worker start time did not change.'
after=$(observe recovered "$old_worker")
printf 'After restart and permission check: %s\n' "$after"
artifact_probe clean
repeated=$(observe repeated "$old_worker")
[[ $repeated == "$after" ]] || fail 'Repeated maintenance changed the recovered history.'
[[ $(observe identity) == "$database" ]] || fail 'PostgreSQL identity changed.'
verify_container "$db" db
verify_container "$processor" processor-a
docker logs "$worker" 2>&1 | python3 -c '
import sys
logs = sys.stdin.buffer.read().lower()
assert all(marker not in logs for marker in (b"native juniper", b"fictional orchid", b"%pdf-"))
'
printf 'Two further maintenance ticks preserved the same attempts, queue history and contacts.\n'
printf 'Content restart rehearsal passed.\n'
