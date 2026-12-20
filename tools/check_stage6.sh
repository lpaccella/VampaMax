#!/usr/bin/env bash
set -euo pipefail

if (( $# == 0 )); then
    echo "Usage: bash tools/check_stage6.sh TEST_LABEL [TEST_LABEL ...]" >&2
    exit 2
fi
cd "$(dirname "${BASH_SOURCE[0]}")/.."
project="vampamax-stage6-$(python3 -c 'import uuid; print(uuid.uuid4().hex)')"
scratch=$(mktemp -d "${TMPDIR:-/tmp}/vampamax-stage6.XXXXXXXX")
export VAMPAMAX_SECRETS_DIR="$(cd "$scratch" && pwd -P)"
started=0

compose() {
    docker compose --env-file /dev/null --project-name "$project" \
        -f compose.yaml -f compose.stage2-smoke.yaml "$@"
}

verify_config() {
    compose config --format json | python3 -c '
import json, sys
config = json.load(sys.stdin)
project = sys.argv[1]
if config["name"] != project:
    sys.exit("Unexpected Compose project.")
for name, volume in config["volumes"].items():
    if volume.get("external") or volume["name"] != f"{project}_{name}":
        sys.exit("Volume is outside the disposable project.")
for name in ("db", "web"):
    service = config["services"][name]
    if service.get("network_mode") != "none" or service.get("ports"):
        sys.exit(f"Unexpected network access for {name}.")
' "$project"
}

cleanup() {
    local result=$? failed=0
    trap - EXIT
    if (( started )); then
        if verify_config && compose down --volumes --rmi local --timeout 5; then
            echo "Removed Compose project $project."
        else
            echo "Could not safely remove project $project." >&2
            failed=1
        fi
    fi
    rm -f "$scratch"/{django_secret_key,postgres_password,credentials_master_key} || failed=1
    rmdir "$scratch" || failed=1
    if (( result == 0 )); then result=$failed; fi
    exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

verify_config
filter="label=com.docker.compose.project=$project"
containers=$(docker ps -aq --filter "$filter")
volumes=$(docker volume ls -q --filter "name=^${project}_")
images=$(docker image ls -q --filter "reference=$project-*")
if [[ -n $containers || -n $volumes || -n $images ]]; then
    echo "Project already exists: $project" >&2
    exit 1
fi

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

echo "Verifying checkout in Compose project $project."
started=1
compose build web
compose up --detach --wait --wait-timeout 60 db
db=$(compose ps -q db)
identity=$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}} {{.HostConfig.NetworkMode}} {{range .Mounts}}{{if eq .Destination "/var/lib/postgresql"}}{{.Name}}{{end}}{{end}}' "$db")
[[ $identity == "$project none ${project}_postgres_data" ]] || {
    echo "Unexpected database container or storage." >&2
    exit 1
}
identity=$(compose exec -T db psql -X -At -v ON_ERROR_STOP=1 -U vampamax -d vampamax \
    -c "SELECT current_setting('server_version_num'), current_database(), current_user, system_identifier FROM pg_control_system()")
[[ $identity == 180007\|vampamax\|vampamax\|* ]] || { echo "Unexpected PostgreSQL identity." >&2; exit 1; }
echo "PostgreSQL version|database|user|cluster: $identity (container $db)"
compose run --rm --no-deps -T web python manage.py migrate --noinput --verbosity 0
compose run --rm --no-deps -T web python manage.py test --noinput -- "$@"
