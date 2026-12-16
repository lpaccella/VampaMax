#!/usr/bin/env bash
set -euo pipefail

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
timeout=${VAMPAMAX_SMOKE_TIMEOUT_SECONDS:-45}
[[ $timeout =~ ^[1-9][0-9]*$ ]] || { echo 'Expected a positive smoke timeout.' >&2; exit 1; }
project="vampamax-stage415-$(python3 -c 'import uuid; print(uuid.uuid4().hex[:12])')"
scratch=$(mktemp -d "${TMPDIR:-/tmp}/vampamax-stage415.XXXXXXXX")
scratch=$(cd "$scratch" && pwd -P)
export VAMPAMAX_SECRETS_DIR="$scratch"
export VAMPAMAX_INVENTORY_REAL_ENABLED=0 VAMPAMAX_INVENTORY_APPROVED_SCOPE=''
project_in_use=0
last_phase='provisioning'

compose() {
    docker compose --env-file /dev/null --project-name "$project" -f "$root/compose.yaml" \
        -f "$root/compose.stage2-smoke.yaml" -f "$scratch/monitor.yaml" "$@"
}

cleanup() {
    local result=$?
    local remaining
    trap - EXIT
    set +e
    if (( result != 0 )); then
        printf 'Project %s failed during %s.\n' "$project" "$last_phase" >&2
        if (( project_in_use )); then
            compose ps --all >&2
            compose logs --tail 40 worker >&2
        fi
    fi
    if (( project_in_use )); then
        if compose down --volumes --rmi local --timeout 5 \
            && remaining=$(docker ps -aq --filter "label=com.docker.compose.project=$project") \
            && [[ -z $remaining ]] \
            && remaining=$(docker volume ls -q --filter "label=com.docker.compose.project=$project") \
            && [[ -z $remaining ]]; then
            printf 'Project %s containers and volumes removed.\n' "$project"
        else
            printf 'Cleanup failed for project %s.\n' "$project" >&2
            result=1
        fi
    fi
    if ! rm -f "$scratch"/{django_secret_key,postgres_password,credentials_master_key,monitor.yaml} \
        "$scratch/control"/{clock,clock.new,hold,before.json} \
        || ! rmdir "$scratch/control" "$scratch"; then
        printf 'Could not remove temporary fixture controls or secrets in %s.\n' "$scratch" >&2
        result=1
    else
        printf 'Temporary fixture controls and secrets removed.\n'
    fi
    exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

fail() { echo "$*" >&2; exit 1; }

observe() {
    compose run --rm --no-deps -T web python manage.py prepare_monitor_smoke "$@" --timeout "$timeout"
}

set_calendar_clock() {
    printf '%s\n' "$1" > "$scratch/control/clock.new"
    mv "$scratch/control/clock.new" "$scratch/control/clock"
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

database_identity() {
    compose exec -T db psql -X -At -v ON_ERROR_STOP=1 -U vampamax -d vampamax -c "
        SELECT current_database(), current_user, system_identifier,
               extract(epoch FROM pg_postmaster_start_time()),
               (inet_server_addr() IS NULL)::text, current_setting('server_version_num')
        FROM pg_control_system()
    "
}

verify_installation() {
    verify_container "$db" db
    verify_container "$worker" worker
    verify_mount "$db" /var/lib/postgresql postgres_data
    verify_mount "$db" /var/run/postgresql postgres_socket
    verify_mount "$worker" /var/run/postgresql postgres_socket
    [[ $(database_identity) == "$database" && $(observe identity) == "$database" ]] \
        || fail 'PostgreSQL identity changed or differs from the observer connection.'
}

mkdir -m 0755 "$scratch/control"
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
    "credentials_master_key": urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii"),
}.items():
    path = directory / filename
    path.write_text(value + "\n", encoding="utf-8")
    path.chmod(0o444)
PY

cat > "$scratch/monitor.yaml" <<YAML
services:
  web:
    environment:
      MONITOR_SMOKE_PROJECT: "$project"
      PGCONNECT_TIMEOUT: "3"
      PGOPTIONS: "-c statement_timeout=3000"
    volumes:
      - type: bind
        source: "${VAMPAMAX_SECRETS_DIR}/control"
        target: /run/monitor-smoke
        read_only: true
  worker:
    command: ["python", "manage.py", "prepare_monitor_smoke", "worker", "--timeout", "$timeout"]
    environment:
      MONITOR_SMOKE_PROJECT: "$project"
      VAMPAMAX_MONITOR_TICK_INTERVAL_SECONDS: "2"
    volumes:
      - type: bind
        source: "${VAMPAMAX_SECRETS_DIR}/control"
        target: /run/monitor-smoke
        read_only: true
YAML

printf 'Project %s. Network mode none. Volumes %s_postgres_data and %s_postgres_socket.\n' \
    "$project" "$project" "$project"
project_in_use=1
compose build web worker
compose up --detach --wait --wait-timeout 60 db
db=$(compose ps -q db)
verify_container "$db" db
verify_mount "$db" /var/lib/postgresql postgres_data
verify_mount "$db" /var/run/postgresql postgres_socket
database=$(database_identity)
[[ $database =~ ^vampamax\|vampamax\|[0-9]+\|[0-9]+\.[0-9]+\|true\|18[0-9]{4}$ ]] \
    || fail "Unexpected PostgreSQL identity: $database"
printf 'PostgreSQL identity: %s\n' "$database"
compose run --rm --no-deps -T web python manage.py migrate --noinput --verbosity 0
seeded=$(observe seed)
printf 'Seeded: %s\n' "$seeded"

last_phase='waiting for Bruma page two'
touch "$scratch/control/hold"
set_calendar_clock '2027-02-27T15:00:00Z'
compose up --detach --no-deps worker
worker=$(compose ps -q worker)
verify_installation
started_at=$(docker inspect -f '{{.State.StartedAt}}' "$worker")

# The previous tick must finish both baselines before February is exposed. A
# following tick claims only the next Bruma cycle and leaves Orla due at 15:00.
observe_baselines=$(observe baseline)
printf 'Before February: %s\n' "$observe_baselines"
set_calendar_clock '2027-02-28T09:00:00Z'
before=$(observe blocked)
printf '%s\n' "$before" > "$scratch/control/before.json"
printf 'Before SIGKILL: %s\n' "$before"

last_phase='verifying the interrupted worker'
verify_installation
printf 'Verified worker %s and PostgreSQL container %s. Sending SIGKILL to the worker.\n' "$worker" "$db"
docker kill --signal SIGKILL "$worker" >/dev/null
[[ $(docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' "$worker") == 'exited 137' ]] \
    || fail "Worker $worker did not exit with SIGKILL."
interrupted=$(observe interrupted --before /run/monitor-smoke/before.json)
printf 'After SIGKILL (exit 137): %s\n' "$interrupted"

last_phase='waiting for recovery and the next Orla cycle'
rm "$scratch/control/hold"
set_calendar_clock '2027-02-28T15:00:00Z'
docker start "$worker" >/dev/null
verify_installation
[[ $(docker inspect -f '{{.State.StartedAt}}' "$worker") != "$started_at" ]] \
    || fail 'The worker container did not acquire a new start time.'
recovered=$(observe recovered --before /run/monitor-smoke/before.json)
printf 'After restart: %s\n' "$recovered"
verify_installation
printf 'Monitor restart rehearsal passed.\n'
