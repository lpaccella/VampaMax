#!/usr/bin/env bash
set -euo pipefail

compose() {
    docker compose --env-file /dev/null --project-name "$project" \
        -f compose.yaml -f compose.stage2-smoke.yaml "$@"
}

cleanup() {
    local result=$?
    if (( project_in_use )); then
        if (( result != 0 )); then
            compose ps --all >&2 || true
        fi
        if ! compose down --volumes --rmi local --timeout 5; then
            printf 'Cleanup failed for project %s.\n' "$project" >&2
            (( result != 0 )) || result=1
        fi
    fi
    if ! rm -f "$scratch"/{django_secret_key,postgres_password,credentials_master_key} \
        || ! rmdir "$scratch"; then
        printf 'Could not remove temporary secrets from %s.\n' "$scratch" >&2
        (( result != 0 )) || result=1
    fi
    exit "$result"
}

check_database_suite() (
    project="vampamax-stage214-$(python3 -c 'import uuid; print(uuid.uuid4().hex)')"
    scratch=$(mktemp -d "${TMPDIR:-/tmp}/vampamax-stage214.XXXXXXXX")
    project_in_use=0
    trap cleanup EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    export VAMPAMAX_SECRETS_DIR
    VAMPAMAX_SECRETS_DIR=$(cd "$scratch" && pwd -P)

    existing_containers=$(docker ps -aq --filter "label=com.docker.compose.project=$project")
    if [[ -n $existing_containers ]]; then
        printf 'Containers already exist for project %s.\n' "$project" >&2
        exit 1
    fi
    for volume in postgres_data postgres_socket; do
        if docker volume inspect "${project}_${volume}" >/dev/null 2>&1; then
            printf 'Volume %s_%s already exists.\n' "$project" "$volume" >&2
            exit 1
        fi
    done

    python3 - "$scratch" <<'PY'
from base64 import urlsafe_b64encode
from pathlib import Path
import secrets
import sys

directory = Path(sys.argv[1])
for name, value in {
    "django_secret_key": secrets.token_urlsafe(64),
    "postgres_password": secrets.token_urlsafe(64),
    "credentials_master_key": urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii"),
}.items():
    path = directory / name
    path.write_text(value + "\n", encoding="utf-8")
    path.chmod(0o444)
PY

    printf '\nChecking the uv lock in Compose project %s.\n' "$project"
    project_in_use=1
    compose build web
    compose run --rm --no-deps -T -e UV_NO_CACHE=1 web uv lock --check

    printf '\nMigrating a fresh PostgreSQL 18 database.\n'
    compose up --detach --wait --wait-timeout 60 db
    server_version=$(compose exec -T db psql -X -At -v ON_ERROR_STOP=1 \
        -U vampamax -d vampamax -c 'SHOW server_version')
    printf 'PostgreSQL server version: %s\n' "$server_version"
    if [[ $server_version != 18.* ]]; then
        printf 'Expected PostgreSQL 18.\n' >&2
        exit 1
    fi
    compose run --rm --no-deps -T web python manage.py migrate --noinput

    printf '\nChecking for missing Django migrations.\n'
    compose run --rm --no-deps -T web python manage.py makemigrations --check --dry-run

    printf '\nRunning the Django test suite.\n'
    compose run --rm --no-deps -T web python manage.py test --noinput
)

cd "$(dirname "${BASH_SOURCE[0]}")/.."

printf 'Running the stage 1 unittest suite.\n'
python3 -B -m unittest discover -s tests -p 'test_stage1_*.py'

check_database_suite

printf '\nRunning the worker restart check.\n'
bash tools/check_worker_restart.sh

printf '\nStage 2 checks passed.\n'
