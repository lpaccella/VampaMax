#!/usr/bin/env bash
set -euo pipefail

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
timeout=${VAMPAMAX_SMOKE_TIMEOUT_SECONDS:-45}
[[ $timeout =~ ^[1-9][0-9]*$ ]] || { echo 'Expected a positive smoke timeout.' >&2; exit 1; }
project="vampamax-stage316-$(python3 -c 'import uuid; print(uuid.uuid4().hex[:12])')"
scratch=$(mktemp -d "${TMPDIR:-/tmp}/vampamax-stage316.XXXXXXXX")
scratch=$(cd "$scratch" && pwd -P)
export VAMPAMAX_SECRETS_DIR="$scratch"
export VAMPAMAX_INVENTORY_REAL_ENABLED=0 VAMPAMAX_INVENTORY_APPROVED_SCOPE=''
project_in_use=0
last_state='No inventory run observed yet.'

compose() {
    docker compose --env-file /dev/null --project-name "$project" -f "$root/compose.yaml" \
        -f "$root/compose.stage2-smoke.yaml" -f "$scratch/worker.yaml" "$@"
}

cleanup() {
    local result=$?
    trap - EXIT
    set +e
    if (( result != 0 )); then
        printf 'Project %s failed. Last observed state: %s\n' "$project" "$last_state" >&2
        if (( project_in_use )); then
            compose ps --all >&2
            compose logs --tail 30 worker >&2
        fi
    fi
    if (( project_in_use )); then
        compose down --volumes --rmi local --timeout 5 || result=1
    fi
    rm -f "$scratch"/{django_secret_key,postgres_password,credentials_master_key,worker.yaml,gate/hold}
    rmdir "$scratch/gate" "$scratch" || result=1
    exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

fail() { echo "$*" >&2; exit 1; }

observe() {
    compose run --rm --no-deps -T web python manage.py prepare_inventory_smoke "$@" --timeout "$timeout"
}

record_phase() {
    local state
    state=$(observe "$@") || return $?
    last_state=$state
}

verify_container() {
    local id=$1 service=$2 labels
    [[ $id =~ ^[0-9a-f]{64}$ && $(compose ps -q "$service") == "$id" ]] \
        || fail "Container identity changed for $service."
    labels=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}} {{.HostConfig.NetworkMode}}' "$id")
    [[ $labels == "$project $service none" ]] || fail "Unexpected container identity: $labels"
}

verify_mount() {
    local container=$1 destination=$2 volume=$3 mounted owner
    mounted=$(docker inspect -f "{{range .Mounts}}{{if eq .Destination \"$destination\"}}{{.Type}} {{.Name}}{{end}}{{end}}" "$container")
    [[ $mounted == "volume ${project}_$volume" ]] || fail "Unexpected mount: $destination $mounted"
    owner=$(docker volume inspect -f '{{index .Labels "com.docker.compose.project"}} {{index .Labels "com.docker.compose.volume"}}' "${project}_$volume")
    [[ $owner == "$project $volume" ]] || fail "Unexpected volume labels: $owner"
}

printf 'Project %s. Network mode none. Volumes %s_postgres_data, %s_postgres_socket. Worker %s-worker-1.\n' \
    "$project" "$project" "$project" "$project"
mkdir "$scratch/gate"
touch "$scratch/gate/hold"
existing=$(docker ps -aq --filter "label=com.docker.compose.project=$project")
[[ -z $existing ]] || fail "Containers already exist for $project."
for volume in postgres_data postgres_socket; do
    if docker volume inspect "${project}_$volume" >/dev/null 2>&1; then
        fail "Volume ${project}_$volume already exists."
    fi
done

python3 - "$scratch" <<'PY'
from base64 import urlsafe_b64encode
from pathlib import Path
import secrets
import sys

directory = Path(sys.argv[1])
for filename, value in {
    "django_secret_key": secrets.token_urlsafe(64),
    "postgres_password": secrets.token_urlsafe(64),
    "credentials_master_key": urlsafe_b64encode(secrets.token_bytes(32)).decode(),
}.items():
    path = directory / filename
    path.write_text(value + "\n", encoding="utf-8")
    path.chmod(0o444)
PY
chmod 0755 "$scratch/gate"
cat > "$scratch/worker.yaml" <<YAML
services:
  web:
    environment:
      INVENTORY_SMOKE_PROJECT: "$project"
      PGCONNECT_TIMEOUT: "3"
      PGOPTIONS: "-c statement_timeout=3000"
  worker:
    command: ["python", "manage.py", "prepare_inventory_smoke", "worker", "--timeout", "$timeout"]
    environment:
      INVENTORY_SMOKE_PROJECT: "$project"
    volumes:
      - type: bind
        source: "\${VAMPAMAX_SECRETS_DIR}/gate"
        target: /run/inventory-smoke
        read_only: true
YAML

project_in_use=1
compose build web worker
compose up --detach --wait --wait-timeout 60 db
db=$(compose ps -q db)
verify_container "$db" db
verify_mount "$db" /var/lib/postgresql postgres_data
compose run --rm --no-deps -T web python manage.py migrate --noinput --verbosity 0
run_id=$(observe seed)
[[ $run_id =~ ^[1-9][0-9]*$ ]] || fail "Unexpected run ID: $run_id"
last_state="Seeded run $run_id"
echo "$last_state"

compose up --detach --no-deps worker
worker=$(compose ps -q worker)
record_phase blocked --run-id "$run_id"
printf 'Before SIGKILL: %s\n' "$last_state"
queue_id=$(python3 -c 'import json, sys; print(json.load(sys.stdin)["deliveries"][1]["id"])' <<<"$last_state")
verify_container "$worker" worker
verify_container "$db" db
verify_mount "$db" /var/lib/postgresql postgres_data
verify_mount "$db" /var/run/postgresql postgres_socket
verify_mount "$worker" /var/run/postgresql postgres_socket
printf 'Verified worker %s, database %s and project volumes. Sending SIGKILL.\n' "$worker" "$db"
docker kill --signal SIGKILL "$worker" >/dev/null
[[ $(docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' "$worker") == 'exited 137' ]] \
    || fail "Worker $worker did not exit with SIGKILL."
record_phase interrupted --run-id "$run_id" --queue-id "$queue_id"
printf 'After SIGKILL: %s\n' "$last_state"

rm "$scratch/gate/hold"
docker start "$worker" >/dev/null
verify_container "$worker" worker
record_phase recovered --run-id "$run_id" --queue-id "$queue_id"
printf 'After restart: %s\n' "$last_state"
