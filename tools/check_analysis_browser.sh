#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
root=$PWD
chrome=${VAMPAMAX_CHROME:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}
[[ -x $chrome ]] || { echo 'Set VAMPAMAX_CHROME to a local Chrome executable.' >&2; exit 2; }
command -v node >/dev/null
node -e 'if(typeof WebSocket!=="function" || typeof fetch!=="function") process.exit(1)'
project="vampamax-browser6-$(python3 -c 'from uuid import uuid4; print(uuid4().hex[:12])')"
scratch=$(mktemp -d "${TMPDIR:-/tmp}/vampamax-browser6.XXXXXXXX")
scratch=$(cd "$scratch" && pwd -P)
export VAMPAMAX_SECRETS_DIR="$scratch"
export VAMPAMAX_INVENTORY_REAL_ENABLED=0 VAMPAMAX_INVENTORY_APPROVED_SCOPE=''
export BROWSER_EVIDENCE_DIR
BROWSER_EVIDENCE_DIR=$(mktemp -d "${TMPDIR:-/tmp}/vampamax-browser6-evidence.XXXXXXXX")
started=0
chrome_pid=''
compose() {
    docker compose --env-file /dev/null --project-name "$project" -f compose.yaml \
        -f compose.stage2-smoke.yaml -f "$scratch/browser.yaml" "$@"
}
verify() {
    compose config --format json | python3 -c '
import json, sys
c=json.load(sys.stdin)
assert c["name"]==sys.argv[1]
assert c["services"]["db"]["network_mode"]=="none" and not c["services"]["db"].get("ports")
assert c["services"]["worker"]["network_mode"]=="none"
ports=c["services"]["web"]["ports"]
assert len(ports)==1 and ports[0]["host_ip"]=="127.0.0.1" and str(ports[0]["published"])==sys.argv[2]
assert all(not v.get("external") and v["name"].startswith(sys.argv[1]+"_") for v in c["volumes"].values())
' "$project" "$VAMPAMAX_WEB_PORT"
}
cleanup() {
    local result=$?
    trap - EXIT
    set +e
    if [[ -n $chrome_pid ]]; then kill "$chrome_pid" 2>/dev/null; wait "$chrome_pid" 2>/dev/null; fi
    if (( started )); then
        if verify && compose down --volumes --rmi local --timeout 5; then
            [[ -z $(docker ps -aq --filter "label=com.docker.compose.project=$project") ]] || result=1
            [[ -z $(docker volume ls -q --filter "label=com.docker.compose.project=$project") ]] || result=1
            [[ -z $(docker network ls -q --filter "label=com.docker.compose.project=$project") ]] || result=1
            [[ -z $(docker image ls -q --filter "reference=$project-*") ]] || result=1
        else result=1; fi
    fi
    rm -rf "$scratch"
    echo "Browser evidence: $BROWSER_EVIDENCE_DIR; project $project cleaned (exit $result)."
    exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
mkdir "$scratch/control"
touch "$scratch/control/contacts"
chmod 666 "$scratch/control/contacts"
python3 - "$scratch" <<'PY'
from base64 import urlsafe_b64encode
from pathlib import Path
import secrets, sys
for name in ("django_secret_key", "postgres_password", "credentials_master_key"):
    path=Path(sys.argv[1])/name
    path.write_bytes(urlsafe_b64encode(secrets.token_bytes(32))+b"\n")
    path.chmod(0o444)
PY
export VAMPAMAX_WEB_PORT
VAMPAMAX_WEB_PORT=$(python3 - <<'PY'
import socket
with socket.socket() as sock:
    sock.bind(('127.0.0.1',0))
    print(sock.getsockname()[1])
PY
)
cat > "$scratch/browser.yaml" <<YAML
services:
  web:
    network_mode: bridge
    ports:
      - "127.0.0.1:$VAMPAMAX_WEB_PORT:8000"
    volumes:
      - "$scratch/control:/run/browser-fixture:ro"
  worker:
    volumes:
      - "$scratch/control:/run/browser-fixture"
YAML
verify
[[ -z $(docker ps -aq --filter "label=com.docker.compose.project=$project") ]]
[[ -z $(docker volume ls -q --filter "name=^${project}_") ]]
echo "Browser project $project, web 127.0.0.1:$VAMPAMAX_WEB_PORT, PostgreSQL and fixture worker network none."
started=1
compose build web worker
compose up -d --wait --wait-timeout 60 db
compose run --rm --no-deps -T web python manage.py migrate --noinput --verbosity 0
compose run --rm --no-deps -T web python tools/analysis_browser_fixture.py seed
compose up -d --no-deps web
"$chrome" --headless=new --remote-debugging-address=127.0.0.1 --remote-debugging-port=0 \
    --user-data-dir="$scratch/chrome" --disable-background-networking --disable-component-update \
    --disable-sync --no-first-run --no-default-browser-check --disable-extensions \
    about:blank > "$scratch/chrome.log" 2>&1 &
chrome_pid=$!
for _ in {1..100}; do
    [[ -s $scratch/chrome/DevToolsActivePort ]] && break
    sleep .1
done
export BROWSER_DEBUG_PORT
BROWSER_DEBUG_PORT=$(head -n 1 "$scratch/chrome/DevToolsActivePort")
node tools/analysis_browser.mjs proposal
compose run --rm --no-deps -T web python tools/analysis_browser_fixture.py rejected
node tools/analysis_browser.mjs accept
compose run --rm --no-deps -T worker python tools/analysis_browser_fixture.py deliver
compose run --rm --no-deps -T web python tools/analysis_browser_fixture.py waiting
node tools/analysis_browser.mjs increase
compose run --rm --no-deps -T worker python tools/analysis_browser_fixture.py deliver
node tools/analysis_browser.mjs complete
compose run --rm --no-deps -T web python tools/analysis_browser_fixture.py complete
compose run --rm --no-deps -T worker python tools/analysis_browser_fixture.py deliver
compose run --rm --no-deps -T web python tools/analysis_browser_fixture.py complete
echo 'Analysis browser walkthrough passed; PostgreSQL and redelivery agree.'
