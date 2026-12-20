#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
project="vampamax-handoff-$(python3 -c 'import uuid; print(uuid.uuid4().hex)')"
printf 'Checking Compose project %s.\n' "$project"
scratch=$(mktemp -d "${TMPDIR:-/tmp}/vampamax-handoff.XXXXXXXX")
export VAMPAMAX_SECRETS_DIR="$scratch"
compose() {
    docker compose --env-file /dev/null --project-name "$project" -f compose.yaml \
        -f compose.stage2-smoke.yaml --profile processor "$@"
}
started=0
worker="$project-client"
cleanup() {
    local result=$?
    if (( started )); then
        if docker container inspect "$worker" >/dev/null 2>&1; then
            docker rm -f "$worker" >/dev/null || result=1
        fi
        compose down --volumes --rmi local --timeout 3 || result=1
    fi
    rm -f "$scratch"/{django_secret_key,postgres_password,credentials_master_key} || result=1
    rmdir "$scratch" || result=1
    exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
existing=$(docker ps -aq --filter "label=com.docker.compose.project=$project")
[[ -z $existing ]]
for volume in handoff_a handoff_b postgres_socket postgres_data; do
    if docker volume inspect "${project}_$volume" >/dev/null 2>&1; then exit 1; fi
done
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
started=1
compose build worker processor-a processor-b
compose up -d --no-deps processor-a processor-b
compose run --name "$worker" -d --no-deps -T worker sleep 900 >/dev/null

# The host observes each private mount while both worker streams are paused.
python3 - "$worker" "$(compose ps -q processor-a)" "$(compose ps -q processor-b)" <<'PY'
from pathlib import Path
import subprocess
import sys
import time
from uuid import UUID

worker, *processors = sys.argv[1:]

def execute(container, *args, check=True):
    return subprocess.run(["docker", "exec", container, *args], check=check,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

client = """
import asyncio
import hashlib
from pathlib import Path
import sys
from tempfile import TemporaryFile
from uuid import UUID
from content.processing import ProcessingResult, process_response
from content.temporary import CompletedResponse

class Fixture(CompletedResponse):
    async def aiter_bytes(self):
        yield self.file.read(65536)
        await self.release.wait()
        async for part in super().aiter_bytes():
            yield part

async def send(number, release):
    data = bytes([number]) * (65536 + number)
    digest = hashlib.sha256(data).hexdigest()
    attempt = UUID(int=number)
    with TemporaryFile() as file:
        file.write(data)
        file.seek(0)
        metadata = type("Metadata", (), dict(status_code=200, headers={}, peer_ip=None))
        response = Fixture(metadata, file, digest)
        response.release = release
        result = await process_response(response, attempt_id=attempt)
        assert result == ProcessingResult(attempt, len(data), digest)

async def gate(name):
    while not Path("/tmp", name).exists():
        await asyncio.sleep(.05)

async def main():
    first = int(sys.argv[1])
    release = asyncio.Event()
    a = asyncio.create_task(send(first, release))
    b = asyncio.create_task(send(first + 1, release))
    await gate(f"observed-{first}")
    if first == 3:
        a.cancel()
        try:
            await a
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError("Cancellation did not propagate")
        await gate("cancel-observed")
    release.set()
    if first == 1:
        await a
    await b

asyncio.run(asyncio.wait_for(main(), 65))
"""

def wait_for(probe):
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        result = probe()
        if result:
            return result
        time.sleep(.1)
    raise RuntimeError("Timed out waiting for isolated handoff state")

def current_input(container):
    result = execute(container, "sh", "-c",
                     'for f in /tmp/*/input; do [ -f "$f" ] && [ "$(wc -c < "$f")" -eq 65536 ] && echo "$f"; done',
                     check=False)
    return result.stdout.strip()

def cleaned(container):
    return execute(container, "sh", "-c",
                   '[ -S /run/handoff/receive.sock ] && [ -z "$(ls -A /tmp)" ]',
                   check=False).returncode == 0

for first in (1, 3):
    with subprocess.Popen(["docker", "exec", worker, "python", "-c", client, str(first)]) as job:
        try:
            paths = [wait_for(lambda: current_input(container)) for container in processors]
            ids = [Path(path).parent.name.split("-")[0] for path in paths]
            assert set(ids) == {UUID(int=i).hex for i in (first, first + 1)}
            for index, container in enumerate(processors):
                other = paths[1 - index]
                assert execute(container, "python", "-c", """
from pathlib import Path
import sys
try:
    Path(sys.argv[1]).read_bytes()
except FileNotFoundError:
    pass
else:
    raise AssertionError("Foreign input accessible")
""", other).returncode == 0
            execute(worker, "touch", f"/tmp/observed-{first}")
            if first == 3:
                cancelled = ids.index(UUID(int=first).hex)
                wait_for(lambda: cleaned(processors[cancelled]))
                assert current_input(processors[1 - cancelled]) == paths[1 - cancelled]
                execute(worker, "touch", "/tmp/cancel-observed")
            assert job.wait(timeout=25) == 0
            for container in processors:
                wait_for(lambda: cleaned(container))
        finally:
            if job.poll() is None:
                job.kill()
# Exercise the receiver independently of the worker's own size and framing checks.
execute(worker, "python", "-c", """
import asyncio
from hashlib import sha256
from uuid import uuid4
from content.processing import HEADER, RESULT, _connect
from content.temporary import ABSOLUTE_BYTES

async def probe(length, body, expected_status, expected_count):
    identity = uuid4().bytes
    reader, writer = await _connect()
    try:
        writer.write(HEADER.pack(identity, length) + body)
        writer.write_eof()
        receipt = RESULT.unpack(await reader.readexactly(RESULT.size))
        assert receipt[:3] == (identity, expected_status, expected_count)
        if expected_status == 0:
            assert receipt[3] == sha256(b"").digest()
    finally:
        writer.close()

async def main():
    await probe(ABSOLUTE_BYTES + 1, b"", 1, 0)
    await probe(5, b"ab", 1, 2)
    await probe(2, b"ab", 1, 2)
    await probe(2, b"abCX", 1, 2)
    await probe(0, b"C", 0, 0)

asyncio.run(asyncio.wait_for(main(), 45))
""")
for container in processors:
    wait_for(lambda: cleaned(container))
print("Oversize, incomplete, uncommitted, trailing and empty frames checked.")
print("Concurrent receipts, cross-attempt isolation, cancellation and cleanup passed.")
PY
