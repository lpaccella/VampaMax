#!/usr/bin/env bash
set -euo pipefail

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
timeout=${VAMPAMAX_SMOKE_TIMEOUT_SECONDS:-45}
fail() { echo "$*" >&2; exit 1; }
[[ $timeout =~ ^[1-9][0-9]*$ ]] || fail 'Expected a positive smoke timeout.'
project="vampamax-stage727-$(python3 -c 'import uuid; print(uuid.uuid4().hex[:12])')"
scratch=$(mktemp -d "${TMPDIR:-/tmp}/vampamax-stage727.XXXXXXXX")
scratch=$(cd "$scratch" && pwd -P)
export VAMPAMAX_SECRETS_DIR="$scratch"
export VAMPAMAX_INVENTORY_REAL_ENABLED=0 VAMPAMAX_INVENTORY_APPROVED_SCOPE=''
export VAMPAMAX_TELEGRAM_REAL_ENABLED=0 VAMPAMAX_TELEGRAM_TOKEN_FILE=''
export VAMPAMAX_TELEGRAM_PRIVATE_ORIGIN='' VAMPAMAX_TELEGRAM_ALLOWED_HOST=''
started=0
phase=setup

compose() {
    docker compose --env-file /dev/null --project-name "$project" -f "$root/compose.yaml" \
        -f "$root/compose.stage2-smoke.yaml" -f "$scratch/notifications.yaml" "$@"
}

verify_config() {
    compose config --format json | python3 -c '
import json, sys
from pathlib import Path
config = json.load(sys.stdin)
project, scratch = sys.argv[1], Path(sys.argv[2])
if config["name"] != project or set(config["services"]) != {"db", "web", "worker"}:
    sys.exit("Unexpected Compose project or services.")
for name, volume in config["volumes"].items():
    if volume.get("external") or volume["name"] != f"{project}_{name}":
        sys.exit("Unexpected volume scope.")
for name, service in config["services"].items():
    if service.get("network_mode") != "none" or service.get("ports") or service.get("container_name"):
        sys.exit("Unexpected network or container settings.")
    if name != "db" and service.get("image", f"{project}-{name}") != f"{project}-{name}":
        sys.exit("Unexpected application image.")
    for mount in service.get("volumes", []):
        if mount["type"] == "bind" and Path(mount["source"]) not in (scratch/"control", scratch/"requests"):
            sys.exit("Unexpected host mount.")
for name, secret in config["secrets"].items():
    expected = Path("/dev/null") if name == "telegram_token" else scratch / name
    if Path(secret["file"]) != expected:
        sys.exit("Unexpected secret source.")
' "$project" "$scratch"
}

project_empty() {
    local filter="label=com.docker.compose.project=$project" remaining
    remaining=$(docker ps -aq --filter "$filter") && [[ -z $remaining ]] &&
        remaining=$(docker volume ls -q --filter "name=^${project}_") && [[ -z $remaining ]] &&
        remaining=$(docker volume ls -q --filter "$filter") && [[ -z $remaining ]] &&
        remaining=$(docker network ls -q --filter "$filter") && [[ -z $remaining ]] &&
        remaining=$(docker image ls -q --filter "reference=$project-*") && [[ -z $remaining ]]
}

remove_project_images() {
    local service tag image
    for service in web worker; do
        tag="$project-$service:latest"
        image=$(docker image ls -q --filter "reference=$tag") || return 1
        if [[ -n $image ]]; then docker image rm "$tag" >/dev/null || return 1; fi
    done
}

cleanup() {
    local result=$?
    trap - EXIT
    set +e
    if (( result )); then echo "Failed during $phase in $project." >&2; fi
    if (( started )); then
        if verify_config && compose down --volumes --timeout 5 && remove_project_images && project_empty; then
            echo "Cleanup: no containers, volumes, networks or image tags left for $project."
        else
            echo "Could not verify project cleanup for $project." >&2
            result=1
        fi
    fi
    rm -f "$scratch"/{django_secret_key,postgres_password,credentials_master_key,notifications.yaml,requests} \
        "$scratch/control"/{identity,hold,before.json} || result=1
    rmdir "$scratch/control" "$scratch" || result=1
    if [[ -e $scratch ]]; then
        echo "Temporary files remain in $scratch." >&2
        result=1
    else
        echo 'Temporary controls, journal and fictional secrets removed.'
    fi
    if (( result == 0 )); then echo 'Notification restart passed.'; fi
    exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

observe() {
    compose run --rm --no-deps -T web python manage.py prepare_notifications_smoke "$1" --timeout "$timeout"
}

show_evidence() {
    python3 -c '
import json, sys
state = json.load(sys.stdin)
print(sys.argv[1])
print("Case | Event | State | Attempts | Requests | Receipt ID | Queue ID/state/worker")
for case in ("before", "possible", "confirmed"):
    row = state[case]
    attempts = row["attempts"]
    receipt = attempts[0]["message_id"] if attempts else None
    jobs = ", ".join("/".join(map(str, job)) for job in row["jobs"])
    print(case, row["event"], row["status"], len(attempts), row["requests"],
          receipt or "-", jobs or "-", sep=" | ")
' "$1"
}

verify_container() {
    local id=$1 service=$2 labels
    [[ $id =~ ^[0-9a-f]{64}$ && $(compose ps -q "$service") == "$id" ]] || fail "Changed $service ID."
    labels=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}} {{.HostConfig.NetworkMode}} {{.State.Running}} {{len .HostConfig.PortBindings}}' "$id")
    [[ $labels == "$project $service none true 0" ]] || fail "Unexpected $service identity."
}

verify_mount() {
    local id=$1 target=$2 volume=$3 mount owner
    mount=$(docker inspect -f "{{range .Mounts}}{{if eq .Destination \"$target\"}}{{.Type}} {{.Name}}{{end}}{{end}}" "$id")
    [[ $mount == "volume ${project}_$volume" ]] || fail "Unexpected mount at $target."
    owner=$(docker volume inspect -f '{{index .Labels "com.docker.compose.project"}} {{index .Labels "com.docker.compose.volume"}}' "${project}_$volume")
    [[ $owner == "$project $volume" ]] || fail "Unexpected owner for $volume."
}

database_identity() {
    compose exec -T db psql -X -At -v ON_ERROR_STOP=1 -U vampamax -d vampamax -c "
        SELECT system_identifier, extract(epoch FROM pg_postmaster_start_time())
        FROM pg_control_system() WHERE current_database() = 'vampamax' AND current_user = 'vampamax'
        AND inet_server_addr() IS NULL AND current_setting('server_version_num') = '180007'
    "
}

verify_database() {
    verify_container "$db" db
    verify_mount "$db" /var/lib/postgresql postgres_data
    verify_mount "$db" /var/run/postgresql postgres_socket
}

worker_identity() {
    docker inspect -f '{{.State.Pid}} {{.State.StartedAt}} {{join .Config.Cmd " "}}' "$worker"
}

verify_installation() {
    verify_config
    verify_database
    [[ $(database_identity) == "$database" ]] || fail 'PostgreSQL cluster or start time changed.'
    verify_container "$worker" worker
    verify_mount "$worker" /var/run/postgresql postgres_socket
    current=$(worker_identity)
    [[ $current =~ ^[1-9][0-9]*\ [^[:space:]]+\  &&
        $current == *" python manage.py prepare_notifications_smoke worker --timeout $timeout" ]] \
        || fail 'Unexpected worker process.'
}

check_logs() {
    docker logs "$worker" 2>&1 | python3 -c '
import sys
from pathlib import Path
logs = sys.stdin.buffer.read()
markers = [b"fictional_restart", b"api.telegram.org", b"inbox.private.example", b"761298341",
           b"Possible exposure", b"Daily summary", b"Analysis budget exhausted"]
for name in ("django_secret_key", "postgres_password", "credentials_master_key"):
    markers.append((Path(sys.argv[1]) / name).read_bytes().strip())
if any(marker in logs for marker in markers):
    sys.exit("Private data found in worker logs.")
' "$scratch"
}

mkdir -m 0755 "$scratch/control"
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
touch "$scratch/control/hold" "$scratch/requests"
chmod 0666 "$scratch/requests"
cat > "$scratch/notifications.yaml" <<YAML
services:
  web:
    environment:
      NOTIFICATIONS_SMOKE_PROJECT: "$project"
      VAMPAMAX_WORKER_HEARTBEAT_SECONDS: "2"
      VAMPAMAX_WORKER_STALLED_SECONDS: "8"
      PGCONNECT_TIMEOUT: "3"
      PGOPTIONS: "-c statement_timeout=3000"
    volumes:
      - "$scratch/control:/run/notifications-smoke:ro"
      - "$scratch/requests:/run/notification-requests:ro"
  worker:
    command: ["python", "manage.py", "prepare_notifications_smoke", "worker", "--timeout", "$timeout"]
    environment:
      NOTIFICATIONS_SMOKE_PROJECT: "$project"
    volumes:
      - "$scratch/control:/run/notifications-smoke:ro"
      - "$scratch/requests:/run/notification-requests"
YAML

verify_config
project_empty || fail "Could not confirm an unused project: $project."
echo "Project $project initially empty. Network none. Storage ${project}_postgres_data and ${project}_postgres_socket."
started=1
phase=provisioning
compose build web worker
compose up --detach --wait --wait-timeout 60 db
db=$(compose ps -q db)
verify_database
database=$(database_identity)
[[ $database =~ ^[0-9]+\|[0-9]+\.[0-9]+$ ]] || fail 'Expected PostgreSQL 18.7 on the private socket.'
printf '%s|%s\n' "$project" "$database" > "$scratch/control/identity"
chmod 0444 "$scratch/control/identity"
echo "PostgreSQL 18.7 vampamax/vampamax container $db, cluster|start $database."
compose run --rm --no-deps -T web python manage.py migrate --noinput --verbosity 0

phase=preparation
initial=$(observe seed)
show_evidence "Initial events" <<<"$initial"
compose up --detach --no-deps worker
worker=$(compose ps -q worker)
verify_installation
original=$current
phase=barriers
before=$(observe blocked)
printf '%s\n' "$before" > "$scratch/control/before.json"
chmod 0444 "$scratch/control/before.json"
show_evidence "Before SIGKILL" <<<"$before"
verify_installation
[[ $current == "$original" ]] || fail 'Worker changed while waiting for the barriers.'
echo "Verified worker $worker, PID ${original%% *}."
phase=interruption
docker kill --signal SIGKILL "$worker" >/dev/null
[[ $(docker wait "$worker") == 137 && $(docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' "$worker") == 'exited 137' ]] \
    || fail 'Missing SIGKILL exit evidence.'
interrupted=$(observe interrupted)
[[ $interrupted == "$before" ]] || fail 'Interrupted state differs from the original evidence.'
echo "After SIGKILL (exit 137): all jobs, events, attempts, requests and receipts unchanged."
check_logs

phase=recovery
rm "$scratch/control/hold"
docker start "$worker" >/dev/null
verify_installation
restarted=$current
[[ ${restarted%% *} != "${original%% *}" && ${restarted#* } != "${original#* }" ]] \
    || fail 'Expected a different PID and worker start time.'
echo "Restarted worker $worker, PID ${restarted%% *}."
recovered=$(observe recovered)
show_evidence "After restart and replay" <<<"$recovered"
verify_installation
[[ $current == "$restarted" ]] || fail 'Worker changed during recovery.'
echo "Same PostgreSQL cluster|start $database. Verified three replays and two more notification ticks."
compose stop --timeout 10 worker
check_logs
