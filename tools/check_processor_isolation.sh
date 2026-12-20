#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
project="vampamax-processor-$(python3 -c 'import uuid; print(uuid.uuid4().hex)')"
printf 'Checking Compose project %s.\n' "$project"
scratch=$(mktemp -d "${TMPDIR:-/tmp}/vampamax-processor.XXXXXXXX")
export VAMPAMAX_SECRETS_DIR="$scratch"
compose() {
    docker compose --env-file /dev/null --project-name "$project" -f compose.yaml "$@"
}
container_name="$project-probe"
started=0
cleanup() {
    local result=$?
    if (( started )); then
        if docker container inspect "$container_name" >/dev/null 2>&1; then
            docker rm -f "$container_name" >/dev/null || result=1
        fi
        compose --profile processor down --volumes --rmi local --timeout 2 || result=1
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
for key in django_secret_key postgres_password credentials_master_key; do
    printf 'fictional-isolation-test\n' > "$scratch/$key"
done
started=1
compose build processor
# A single invocation processes one attempt. A stuck command must hit the real deadline.
container=$(compose run --name "$container_name" --detach --no-deps -T processor sleep 300)
docker inspect "$container" | python3 -c '
import json, sys
c = json.load(sys.stdin)[0]
h = c["HostConfig"]
assert h["NetworkMode"] == "none" and h["IpcMode"] == "none"
assert not h["Privileged"] and h["ReadonlyRootfs"] and h["CapDrop"] == ["ALL"]
assert h["NanoCpus"] == 10**9 and h["Memory"] == h["MemorySwap"] == 512 * 2**20
assert not h["Binds"] and not h["Devices"] and not h["PortBindings"]
assert set(h["Tmpfs"]) == {"/tmp"}
assert all(m["Type"] == "tmpfs" and m["Destination"] == "/tmp" for m in c["Mounts"])
assert h["LogConfig"]["Type"] == "none"
assert c["Config"]["Entrypoint"] == ["/usr/bin/timeout", "--signal=KILL", "120s"]
'
docker exec -i "$container" python - <<'PY'
import errno
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from importlib.metadata import version

from pypdf import PdfReader, PdfWriter

assert sys.version_info[:3] == (3, 14, 10)
assert version("pypdf") == "7.4.0"
assert os.geteuid() == os.getegid() == 10001
status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
assert int(status["CapEff"], 16) == 0 and int(status["NoNewPrivs"]) == 1
assert all(not key.startswith(("POSTGRES_", "DJANGO_", "CREDENTIALS_", "VAMPAMAX_", "PGPASSWORD"))
           for key in os.environ)
assert not Path("/run/secrets").exists()
assert not Path("/var/run/docker.sock").exists()
active = {name for _, name in socket.if_nameindex()
          if int(Path("/sys/class/net", name, "flags").read_text(), 16) & 1}
assert active == {"lo"}, active
assert all(line.split()[-1] == "lo" for line in Path("/proc/net/ipv6_route").read_text().splitlines())
assert not Path("/proc/net/route").read_text().splitlines()[1:]
try:
    Path("/opt/processor/write-probe").touch()
except OSError as exc:
    assert exc.errno == errno.EROFS
else:
    raise AssertionError("Processor root accepted a write")

mount = next(line.split() for line in Path("/proc/mounts").read_text().splitlines()
             if line.split()[1] == "/tmp")
assert mount[2] == "tmpfs" and {"rw", "nodev", "nosuid", "noexec"} <= set(mount[3].split(","))
fs = os.statvfs("/tmp")
assert fs.f_blocks * fs.f_frsize == 512 * 2**20
cg = Path("/sys/fs/cgroup")
quota, period = map(int, (cg / "cpu.max").read_text().split())
assert quota == period and quota > 0
assert int((cg / "memory.max").read_text()) == 512 * 2**20
swap = (cg / "memory.swap.max")
swap_total = next(line for line in Path("/proc/meminfo").read_text().splitlines()
                  if line.startswith("SwapTotal:"))
print("Docker kernel:", swap_total, "container memory.swap.max:",
      swap.read_text().strip() if swap.exists() else "unavailable")
if swap.exists():
    assert int(swap.read_text()) == 0
else:
    assert int(swap_total.split()[1]) == 0

def output(*args):
    return subprocess.check_output(args, stderr=subprocess.STDOUT, text=True)

print(output("pdftoppm", "-v").splitlines()[0])
print(output("tesseract", "--version").splitlines()[0])
assert {"eng", "spa"} <= set(output("tesseract", "--list-langs").splitlines())
with tempfile.TemporaryDirectory() as work:
    pdf = Path(work) / "blank.pdf"
    writer = PdfWriter()
    writer.add_blank_page(72, 72)
    writer.write(pdf)
    assert len(PdfReader(pdf).pages) == 1
    prefix = str(Path(work) / "page")
    output("pdftoppm", "-singlefile", "-png", str(pdf), prefix)
    output("tesseract", prefix + ".png", "stdout", "-l", "spa+eng")
print("Fictional PDF, rasterization, OCR languages and isolation checks passed.")
PY

# Docker timestamps measure the command lifetime independently of the test probes.
status=$(docker wait "$container")
[[ $status == 137 ]]
docker inspect "$container" | python3 -c '
from datetime import datetime
import json, sys
s = json.load(sys.stdin)[0]["State"]
elapsed = (datetime.fromisoformat(s["FinishedAt"].replace("Z", "+00:00"))
           - datetime.fromisoformat(s["StartedAt"].replace("Z", "+00:00"))).total_seconds()
assert not s["OOMKilled"] and 119 <= elapsed <= 125, elapsed
print(f"Processing command terminated after {elapsed:.2f} seconds.")
'
if [[ $(uname -s) == Darwin ]]; then
    sysctl vm.swapusage
fi
