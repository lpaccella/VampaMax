#!/usr/bin/env bash
set -euo pipefail

fail() {
    printf '%s\n' "$*" >&2
    exit 1
}

compose() {
    docker compose --env-file /dev/null --project-name "$project" \
        -f "$root/compose.yaml" -f "$root/compose.stage2-smoke.yaml" "$@"
}

release_gate() {
    if (( gate_open )); then
        (printf 'ROLLBACK;\n\\q\n' >&3) || true
        exec 3>&-
        gate_open=0
        wait "$gate_process"
    fi
}

cleanup() {
    local result=$?
    trap - EXIT
    set +e
    release_gate
    if (( project_in_use )); then
        if (( result != 0 )); then
            compose ps --all >&2
            compose logs --tail 30 worker >&2
        fi
        if ! compose down --volumes --rmi local --timeout 5; then
            printf 'Cleanup failed. Project %s. Temporary files in %s.\n' \
                "$project" "$scratch" >&2
            exit 1
        fi
    fi
    rm -f "$scratch"/{django_secret_key,postgres_password,credentials_master_key,gate-input,gate-pid,gate-errors}
    rmdir "$scratch" || exit 1
    exit "$result"
}

hold_job_row() {
    mkfifo "$scratch/gate-input"
    compose exec -T db psql -X -qAt -v ON_ERROR_STOP=1 -U vampamax -d vampamax \
        -v "job_id=$job_id" -v "hold_timeout=$((2 * wait_timeout + 45))s" \
        <"$scratch/gate-input" >"$scratch/gate-pid" 2>"$scratch/gate-errors" &
    gate_process=$!
    exec 3>"$scratch/gate-input"
    gate_open=1
    cat >&3 <<'SQL'
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL idle_in_transaction_session_timeout = :'hold_timeout';
SELECT id FROM jobs_job WHERE id = :'job_id' FOR UPDATE \gset locked_
SELECT pg_backend_pid() AS pid \gset gate_
\echo :gate_pid
SQL

    local deadline=$((SECONDS + wait_timeout))
    while (( SECONDS < deadline )); do
        if read -r blocker_pid <"$scratch/gate-pid" && [[ $blocker_pid =~ ^[1-9][0-9]*$ ]]; then
            return
        fi
        kill -0 "$gate_process" 2>/dev/null || break
        sleep 0.1
    done
    cat "$scratch/gate-errors" >&2
    fail "Row lock was not confirmed for job $job_id. Last state: $(cat "$scratch/gate-pid")."
}

observe() {
    compose run --rm --no-deps -T -e PGCONNECT_TIMEOUT=3 \
        -e 'PGOPTIONS=-c statement_timeout=3000' web python manage.py check_test_job \
        --job-id "$job_id" --timeout "$wait_timeout" "$@"
}

verify_state() {
    python3 -c '
import json
import sys

state = json.load(sys.stdin)
phase = sys.argv[1]
expected = {
    "active": ("doing", True, 0, False, 0),
    "interrupted": ("doing", False, 0, False, 0),
    "recovered": ("succeeded", False, 1, True, 1),
}[phase]
actual = tuple(state[key] for key in (
    "status", "blocked", "result_count", "expected_result", "retry_events"
))
if actual != expected or state["worker_id"] is None:
    sys.exit(f"Unexpected state in phase {phase}. Last state {json.dumps(state)}")
print(state["queue_id"], state["worker_id"])
' "$1"
}

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
wait_timeout=${VAMPAMAX_SMOKE_TIMEOUT_SECONDS:-45}
[[ $wait_timeout =~ ^[1-9][0-9]*$ ]] || fail 'VAMPAMAX_SMOKE_TIMEOUT_SECONDS must be a positive integer.'
project="vampamax-stage213-$(python3 -c 'import uuid; print(uuid.uuid4().hex[:12])')"
scratch=$(mktemp -d "${TMPDIR:-/tmp}/vampamax-stage213.XXXXXXXX")
scratch=$(cd "$scratch" && pwd -P)
project_in_use=0
gate_open=0
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
export VAMPAMAX_SECRETS_DIR="$scratch"

existing_containers=$(docker ps -aq --filter "label=com.docker.compose.project=$project")
[[ -z $existing_containers ]] || fail "Containers already exist for project $project."
for volume in postgres_data postgres_socket; do
    if docker volume inspect "${project}_${volume}" >/dev/null 2>&1; then
        fail "Volume ${project}_${volume} already exists."
    fi
done

python3 - "$scratch" <<'PY'
import base64
from pathlib import Path
import secrets
import sys

directory = Path(sys.argv[1])
for filename, value in {
    "django_secret_key": secrets.token_urlsafe(64),
    "postgres_password": secrets.token_urlsafe(64),
    "credentials_master_key": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
}.items():
    path = directory / filename
    path.write_text(value + "\n", encoding="utf-8")
    path.chmod(0o444)
PY

printf 'Project %s. Volumes %s_postgres_data and %s_postgres_socket.\n' "$project" "$project" "$project"
project_in_use=1
compose build web worker
compose up --detach --wait --wait-timeout 60 db
db_container=$(compose ps -q db)
db_volume=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql"}}{{.Name}}{{end}}{{end}}' "$db_container")
[[ $db_volume == "${project}_postgres_data" ]] || fail "Unexpected PostgreSQL volume $db_volume."
compose exec -T db psql -X -At -U vampamax -d vampamax -c 'SHOW server_version'
compose run --rm --no-deps -T web python manage.py migrate --noinput --verbosity 0

company_id=$(compose run --rm --no-deps -T web python manage.py shell --verbosity 0 -c \
    'from companies.models import Company; print(Company.objects.create(name="Fictional Worker Restart").pk)')
job_id=$(compose run --rm --no-deps -T web python manage.py enqueue_test_job --company-id "$company_id")
[[ $job_id =~ ^[1-9][0-9]*$ ]] || fail "Unexpected application job ID $job_id."
initial=$(observe)
printf 'Enqueued: %s\n' "$initial"
hold_job_row

compose up --detach --no-deps worker
worker_container=$(compose ps -q worker)
[[ $worker_container =~ ^[0-9a-f]{64}$ ]] || fail 'Expected exactly one worker container.'
worker_labels=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}}' "$worker_container")
[[ $worker_labels == "$project worker" ]] || fail "Unexpected worker labels $worker_labels."
started_at=$(docker inspect -f '{{.State.StartedAt}}' "$worker_container")

active=$(observe --wait-for blocked --lock-holder-pid "$blocker_pid")
printf 'Before SIGKILL: %s\n' "$active"
active_identity=$(verify_state active <<<"$active")
read -r queue_id original_worker <<<"$active_identity"
docker kill --signal SIGKILL "$worker_container" >/dev/null
worker_exit=$(docker wait "$worker_container")
printf 'Worker %s exited with code %s.\n' "$worker_container" "$worker_exit"
[[ $worker_exit == 137 ]] || fail "Expected exit code 137 for worker $worker_container."

interrupted=$(observe --queue-id "$queue_id" --wait-for unblocked --lock-holder-pid "$blocker_pid")
printf 'After SIGKILL: %s\n' "$interrupted"
[[ $(verify_state interrupted <<<"$interrupted") == "$active_identity" ]] \
    || fail 'Expected the original job to remain assigned to the interrupted worker.'
release_gate

docker start "$worker_container" >/dev/null
[[ $(docker inspect -f '{{.State.StartedAt}}' "$worker_container") != "$started_at" ]] \
    || fail 'The worker start time did not change.'
[[ $(compose ps -q db) == "$db_container" ]] || fail 'The PostgreSQL container changed.'

recovered=$(observe --queue-id "$queue_id" --wait-for succeeded)
printf 'After restart: %s\n' "$recovered"
recovered_identity=$(verify_state recovered <<<"$recovered")
read -r _ recovered_worker <<<"$recovered_identity"
[[ $recovered_worker != "$original_worker" ]] || fail 'Expected a new worker registration.'
printf 'Recovered application job %s and queue row %s with exactly one result.\n' "$job_id" "$queue_id"
