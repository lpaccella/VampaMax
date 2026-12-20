#!/usr/bin/env bash
set -euo pipefail

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
cd "$root"
project="vampamax-stage518-$(python3 -c 'from uuid import uuid4; print(uuid4().hex[:12])')"
scratch=$(mktemp -d "${TMPDIR:-/tmp}/vampamax-stage518.XXXXXXXX")
scratch=$(cd "$scratch" && pwd -P)
export VAMPAMAX_SECRETS_DIR="$scratch"
export VAMPAMAX_INVENTORY_REAL_ENABLED=0 VAMPAMAX_INVENTORY_APPROVED_SCOPE=''
started=0

compose() {
    docker compose --env-file /dev/null --project-name "$project" --profile processor \
        -f compose.yaml -f compose.stage2-smoke.yaml -f "$scratch/tests.yaml" "$@"
}

cleanup() {
    local result=$?
    trap - EXIT
    set +e
    if (( started )); then
        if (( result != 0 )); then compose ps --all >&2; fi
        compose down --volumes --rmi local --timeout 5 || result=1
        if [[ -n $(docker ps -aq --filter "label=com.docker.compose.project=$project") \
            || -n $(docker volume ls -q --filter "label=com.docker.compose.project=$project") \
            || -n $(docker network ls -q --filter "label=com.docker.compose.project=$project") \
            || -n $(docker image ls -q --filter "reference=$project-*") ]]; then
            printf 'Resources remain for project %s.\n' "$project" >&2
            result=1
        else
            printf 'Removed project %s resources.\n' "$project"
        fi
    fi
    rm -f "$scratch"/{django_secret_key,postgres_password,credentials_master_key,tests.yaml}
    rmdir "$scratch" || result=1
    exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

[[ -z $(docker ps -aq --filter "label=com.docker.compose.project=$project") ]] \
    || { echo 'Project name is already in use.' >&2; exit 1; }
[[ -z $(docker volume ls -q --filter "label=com.docker.compose.project=$project") ]] \
    || { echo 'Project volume already exists.' >&2; exit 1; }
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
cat > "$scratch/tests.yaml" <<YAML
services:
  processor:
    volumes:
      - type: bind
        source: "$root/processor/tests"
        target: /opt/processor/processor/tests
        read_only: true
YAML
printf 'Stage 5 verification project %s. PostgreSQL uses a private socket.\n' "$project"
started=1
compose build web worker processor-a processor-b
compose up -d --wait --wait-timeout 60 db
version=$(compose exec -T db psql -X -At -v ON_ERROR_STOP=1 -U vampamax -d vampamax -c 'SHOW server_version')
[[ $version == 18.7* ]] || { printf 'Unexpected PostgreSQL version %s.\n' "$version" >&2; exit 1; }
printf 'PostgreSQL %s\n' "$version"
compose run --rm --no-deps -T web python manage.py migrate --noinput --verbosity 0
compose up -d --no-deps processor-a processor-b
printf 'Running content and requested tests with the isolated processor.\n'
compose run --rm --no-deps -T -e VAMPAMAX_TEST_PROCESSOR=1 worker \
    python manage.py test content "$@" --noinput
printf 'Running document and OCR tests in the isolated processor.\n'
compose run --rm --no-deps -T processor \
    python -m unittest discover -s processor/tests -p 'test_*.py'
printf 'Running processor isolation, handoff and interruption rehearsals.\n'
bash tools/check_processor_isolation.sh
bash tools/check_processor_handoff.sh
bash tools/check_content_restart.sh
printf 'Stage 5 acceptance checks passed. Run bash tools/check_stage2.sh for regression.\n'
