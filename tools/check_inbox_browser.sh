#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
chrome=${VAMPAMAX_CHROME:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}
[[ -x $chrome ]] || { echo 'Chrome unavailable. Set VAMPAMAX_CHROME to its executable.' >&2; exit 2; }
node -e 'if(typeof WebSocket!=="function" || typeof fetch!=="function") process.exit(1)'
project="vampamax-browser7-$(python3 -c 'from uuid import uuid4; print(uuid4().hex)')"
scratch=$(mktemp -d "${TMPDIR:-/tmp}/vampamax-browser7.XXXXXXXX")
scratch=$(cd "$scratch" && pwd -P)
export VAMPAMAX_SECRETS_DIR="$scratch"
export VAMPAMAX_INVENTORY_REAL_ENABLED=0 VAMPAMAX_INVENTORY_APPROVED_SCOPE=''
export VAMPAMAX_TELEGRAM_REAL_ENABLED=0 VAMPAMAX_TELEGRAM_TOKEN_FILE=''
export VAMPAMAX_TELEGRAM_PRIVATE_ORIGIN='' VAMPAMAX_TELEGRAM_ALLOWED_HOST=''
started=0
chrome_pid=''

compose() {
    docker compose --env-file /dev/null --project-name "$project" -f compose.yaml \
        -f compose.stage2-smoke.yaml -f "$scratch/browser.yaml" "$@"
}

verify_config() {
    compose config --format json | python3 -c '
import json, sys
config = json.load(sys.stdin)
project, port = sys.argv[1:]
assert config["name"] == project
for name, volume in config["volumes"].items():
    assert not volume.get("external") and volume["name"] == f"{project}_{name}"
for name in ("db", "worker"):
    service = config["services"][name]
    assert service["network_mode"] == "none" and not service.get("ports")
web = config["services"]["web"]
assert web["network_mode"] == "bridge"
binding, = web["ports"]
assert (binding["host_ip"], str(binding["published"]), binding["target"]) == ("127.0.0.1", port, 8000)
assert config["secrets"]["telegram_token"]["file"] == "/dev/null"
' "$project" "$VAMPAMAX_WEB_PORT"
}

empty_project() {
    local resources
    resources=$(docker ps -aq --filter "label=com.docker.compose.project=$project" &&
        docker volume ls -q --filter "name=^${project}_" &&
        docker network ls -q --filter "label=com.docker.compose.project=$project" &&
        docker image ls -q --filter "reference=$project-*") || return 1
    [[ -z $resources ]]
}

cleanup() {
    local result=$? failed=0
    trap - EXIT
    if [[ -n $chrome_pid ]]; then
        kill "$chrome_pid" 2>/dev/null || true
        wait "$chrome_pid" 2>/dev/null || true
    fi
    if (( started )); then
        verify_config && compose down --volumes --rmi local --timeout 5 && empty_project || failed=1
    fi
    rm -rf "$scratch" || failed=1
    if (( failed )) || [[ -e $scratch ]]; then
        echo "Cleanup incomplete for $project." >&2
        exit 1
    fi
    echo "Cleanup verified for $project and temporary browser directory."
    exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
umask 077
export VAMPAMAX_WEB_PORT
VAMPAMAX_WEB_PORT=$(python3 - "$scratch" <<'PY'
from base64 import urlsafe_b64encode
from pathlib import Path
import secrets, socket, sys

for name in ("django_secret_key", "postgres_password", "credentials_master_key", "password"):
    path = Path(sys.argv[1]) / name
    path.write_bytes(urlsafe_b64encode(secrets.token_bytes(32)) + b"\n")
    if name != "password":
        path.chmod(0o444)
with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    print(sock.getsockname()[1])
PY
)
cat > "$scratch/browser.yaml" <<YAML
services:
  web:
    network_mode: bridge
    ports:
      - "127.0.0.1:$VAMPAMAX_WEB_PORT:8000"
YAML

verify_config
empty_project || { echo "Cannot confirm empty project $project." >&2; exit 1; }
echo "Browser project $project. Web 127.0.0.1:$VAMPAMAX_WEB_PORT. Database and fixture have no network."
started=1
compose build web worker
compose up -d --wait --wait-timeout 60 db
db=$(compose ps -q db)
identity=$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}} {{.HostConfig.NetworkMode}} {{range .Mounts}}{{if eq .Destination "/var/lib/postgresql"}}{{.Name}}{{end}}{{end}}' "$db")
[[ $identity == "$project none ${project}_postgres_data" ]] || { echo "Unexpected database storage." >&2; exit 1; }
cluster=$(compose exec -T db psql -X -At -v ON_ERROR_STOP=1 -U vampamax -d vampamax \
    -c "SELECT system_identifier FROM pg_control_system()")
[[ $cluster =~ ^[0-9]+$ ]]
echo "PostgreSQL container $db, cluster $cluster."
fixture() {
    compose run --rm --no-deps -T worker python tools/inbox_browser_fixture.py "$1" "$cluster"
}
compose run --rm --no-deps -T worker python manage.py migrate --noinput --verbosity 0
fixture seed < "$scratch/password" > "$scratch/cases.json"
compose up -d --no-deps web
[[ $(compose port web 8000) == "127.0.0.1:$VAMPAMAX_WEB_PORT" ]]
for _ in {1..30}; do
    if curl --noproxy '*' --fail --silent --max-time 2 \
        "http://127.0.0.1:$VAMPAMAX_WEB_PORT/accounts/login/" -o /dev/null; then
        ready=1
        break
    fi
    sleep .3
done
[[ ${ready:-0} == 1 ]] || { echo "Login page unavailable on loopback." >&2; exit 1; }

"$chrome" --headless=new --remote-debugging-address=127.0.0.1 --remote-debugging-port=0 \
    --user-data-dir="$scratch/chrome" --disable-background-networking --disable-component-update \
    --disable-sync --no-first-run --no-default-browser-check --disable-extensions \
    --host-resolver-rules="MAP * ~NOTFOUND, EXCLUDE 127.0.0.1" --no-proxy-server \
    about:blank > /dev/null 2>&1 &
chrome_pid=$!
for _ in {1..150}; do
    [[ -s $scratch/chrome/DevToolsActivePort ]] && break
    kill -0 "$chrome_pid" 2>/dev/null || break
    sleep .1
done
[[ -s $scratch/chrome/DevToolsActivePort ]] || { echo "Chrome failed to start DevTools." >&2; exit 1; }
export BROWSER_DEBUG_PORT
BROWSER_DEBUG_PORT=$(head -n 1 "$scratch/chrome/DevToolsActivePort")
for size in desktop mobile; do
    node tools/inbox_browser.mjs "$size" browse
    fixture expire
    node tools/inbox_browser.mjs "$size" expired
done
fixture verify < "$scratch/cases.json"
echo 'Chrome inbox walkthrough passed. Physical mobile access remains untested.'
