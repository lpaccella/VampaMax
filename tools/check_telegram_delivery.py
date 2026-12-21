"""One fictional H-17 delivery. See docs/etapa-7/telegram.md for the owner gate."""

import argparse
import base64
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from importlib.metadata import version
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import select
import signal
import socket
import stat
import subprocess
import sys
import tempfile
from uuid import uuid4

UTC = timezone.utc
ROOT = Path(__file__).resolve().parents[1]
DETAIL = "/companies/1/inbox/2/assessments/1/"
V1 = "beed989c64ea4770bb896bf29c18c159cb99bccb99bdf3ebf652f0e255a1c170"
V2 = "63039f9b355a88b8a2cf36f34b50095518cd185dfc538cca49f89fb9780f10c5"
OWNER = "mobile-owner"
REASON = "Check the fictional publication context."
FAKE_ORIGIN = "https://inbox.private.example"
TOKEN = Path("/run/telegram-check-token")
LEDGER = Path("/run/telegram-check-spent")


class Blocked(Exception):
    """Only fixed, non-private diagnostics may leave the checker."""


def require(condition, message="Verification failed."):
    if not condition:
        raise Blocked(message)


def now():
    return datetime.now(UTC)


def digest(data):
    return sha256(data).hexdigest()


def expected_text(origin):
    # Independent contract for the text approved by the owner, including line breaks.
    return (
        "VampaMax · Possible exposure\nHigh priority · Low confidence\n"
        "Company #1 · Resource #2 · Assessment #1\nReview this assessment\n"
        + origin + DETAIL
    )


def utc_time(value):
    require(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value))
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def unique_fields(pairs):
    data = dict(pairs)
    require(len(data) == len(pairs), "Ambiguous approval.")
    return data


def validate(raw, identifier, machine, *, dry):
    require(digest(raw) == identifier, "Approval fingerprint mismatch.")
    grant = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)
    require(set(grant) == {
        "d7_12", "d7_13", "bot_id", "private_owner_chat", "machine", "mobile",
        "origin", "tls", "port", "start", "end", "maximum", "text_sha256",
    })
    require(grant["d7_12"] is True and grant["d7_13"] is True)
    require(grant["machine"] == machine and machine and grant["mobile"].strip())
    require(grant["tls"] == "tailscale-serve-https")
    require(type(grant["port"]) is int and 1024 <= grant["port"] <= 65535)
    for field in ("bot_id", "private_owner_chat", "maximum"):
        require(type(grant[field]) is int and 0 < grant[field] < 2**63)
    require(grant["maximum"] == 1)
    origin = grant["origin"]
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    require(origin == FAKE_ORIGIN if dry else
            re.fullmatch(rf"https://{label}\.{label}\.ts\.net", origin))
    require(grant["text_sha256"] == digest(expected_text(origin).encode()))
    start, end = utc_time(grant["start"]), utc_time(grant["end"])
    require(start <= now() < end <= start + timedelta(minutes=45), "Outside approved UTC window.")
    return grant


def private_path(path, *, directory=False):
    info = path.lstat()
    require(path.resolve() == path and not path.is_relative_to(ROOT))
    require(info.st_uid == os.getuid() and not info.st_mode & 0o077)
    require(stat.S_ISDIR(info.st_mode) if directory else
            stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    return path


def owner_approval(folder, identifier):
    require(re.fullmatch("[0-9a-f]{64}", identifier), "Invalid approval ID.")
    private_path(folder, directory=True)
    require(private_path(folder / "approved.sha256").read_text().strip() == identifier,
            "No matching owner approval.")
    raw = private_path(folder / "approval.json").read_bytes()
    grant = validate(raw, identifier, os.uname().nodename, dry=False)
    spent = private_path(folder / "spent", directory=True)
    require(not os.path.lexists(spent / identifier), "Already consumed. No resend.")
    return raw, grant


def consume(spent, identifier):
    # O_EXCL arbitrates independent processes. Even an empty marker is terminal.
    require(re.fullmatch("[0-9a-f]{64}", identifier))
    try:
        fd = os.open(spent / identifier, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
    except FileExistsError:
        raise Blocked("Already consumed. No resend.") from None
    with os.fdopen(fd, "w") as marker:
        marker.write(now().isoformat() + "\n")
        marker.flush()
        os.fsync(marker.fileno())
    directory = os.open(spent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def seed(password):
    from django.contrib.auth import get_user_model
    from inbox.test_fixtures import create_assessment, create_company_query, make_reference, record_page

    get_user_model().objects.create_user(username=OWNER, password=password)
    query = create_company_query("Bruma Nácar", "bruma.example")
    first = datetime(2026, 12, 19, 12, tzinfo=UTC)
    original = make_reference("H-17", first)
    stable = make_reference("H-16", first - timedelta(days=2))
    record_page(query, [stable], first - timedelta(days=1))
    revised = replace(original, size_bytes=220, modified_at=first + timedelta(hours=2))
    for index, reference in enumerate((original, revised), 1):
        instant = first + timedelta(hours=index)
        row = record_page(query, [stable, reference], instant)["H-17"]
        assessment = create_assessment(row, priority="high", at=instant)
        require(assessment.pk == index and assessment.resource_id == 2)


def create_alert(chat):
    from analysis.models import Assessment
    from inbox.queries import inbox_resources
    from notifications.models import NotificationItem, NotificationPreferences
    from notifications.test_events import activate

    v1, v2 = Assessment.objects.all()
    require(v1.resource.path == "H-17.pdf" and v1.resource_id == v2.resource_id == 2
            and (v1.evidence_version, v2.evidence_version) == (V1, V2)
            and v1.review_state == v2.review_state == "pending")
    resource = inbox_resources(v1.resource.company_source.company).get(pk=v1.resource_id)
    require(resource.current_assessment_id == v2.pk and resource.current_version == v2.evidence_version)
    preferences = activate(NotificationPreferences.objects.first() or NotificationPreferences(), chat)
    item = NotificationItem.record(preferences=preferences, assessment=v1, alert=True)
    require(item.company_id == 1 and item.evidence_version == v1.evidence_version)
    return item.alert


def send_once(event, raw, identifier, machine, spent, token, mock=None):
    import httpx
    from django.test import override_settings
    from notifications.config import load_sender_config
    from notifications.delivery import deliver_event
    from notifications.messages import NotificationMessage
    from notifications.tasks import _TelegramTransport

    dry = mock is not None
    grant = validate(raw, identifier, machine, dry=dry)
    origin = grant["origin"]
    if not dry:
        require(token == TOKEN and spent == LEDGER and {str(token), str(spent)} <= mount_points())
    else:
        require(isinstance(mock, httpx.MockTransport))

    with override_settings(
        TELEGRAM_SENDER=True, TELEGRAM_REAL_ENABLED=True, TELEGRAM_TOKEN_FILE=str(token),
        TELEGRAM_ALLOWED_HOST=origin[8:], TELEGRAM_PRIVATE_ORIGIN=origin,
    ):
        config = load_sender_config(recipient=event.recipient)
        require(config.chat_id == grant["private_owner_chat"])
        require(config.token.partition(":")[0] == str(grant["bot_id"]))
        require(NotificationMessage(event).text == expected_text(origin))
        validate(raw, identifier, machine, dry=dry)
        consume(spent, identifier)

        class CheckedTransport(httpx.BaseTransport):
            used = False

            def handle_request(self, request):
                require(not self.used)
                self.used = True
                require(request.method == "POST" and str(request.url) ==
                        f"https://api.telegram.org/bot{config.token}/sendMessage")
                require(json.loads(request.content) == {
                    "chat_id": config.chat_id, "text": expected_text(origin),
                    "link_preview_options": {"is_disabled": True},
                })
                require((spent / identifier).is_file())
                validate(raw, identifier, machine, dry=dry)
                return transport.handle_request(request)

            def close(self):
                transport.close()

        transport = mock if dry else _TelegramTransport()
        status = deliver_event(event_id=event.pk, transport=CheckedTransport())
        event.refresh_from_db()
        attempt = event.attempts.get()
        require(status == event.status and attempt.number == 1 and attempt.possible_send_at)
        if status == "sent":
            require(attempt.result == "accepted" and attempt.message_id)
        else:
            require(attempt.message_id is None)
        # A marker without this line is also spent, including after a crash.
        with (spent / identifier).open("a") as marker:
            marker.write(f"{now().isoformat()} {status} receipt={attempt.message_id is not None}\n")
            marker.flush()
            os.fsync(marker.fileno())
        return status


def mount_points():
    return {line.split()[4] for line in Path("/proc/self/mountinfo").read_text().splitlines()}


def review_check():
    from analysis.models import Assessment

    v1, v2 = Assessment.objects.all()
    review = v1.reviews.get()
    require((v1.evidence_version, v2.evidence_version) == (V1, V2))
    require(review.reviewer.username == OWNER and review.reason == REASON
            and review.state == "in_review" and review.reviewed_at.utcoffset() == timedelta(0))
    require(v2.review_state == "pending" and not v2.reviews.exists())


def local_walkthrough(path, password):
    from django.contrib.sessions.models import Session
    from django.test import Client
    from django.urls import resolve
    from analysis.models import Assessment

    client = Client(enforce_csrf_checks=True, HTTP_HOST="localhost")
    v1 = Assessment.objects.get(pk=1)
    require(resolve(path).kwargs == {"pk": 1, "resource_pk": 2, "assessment_pk": 1})
    for session in ("closed", "expired"):
        if session == "expired":
            require(Session.objects.filter(session_key=client.session.session_key).update(
                expire_date=now() - timedelta(seconds=1)) == 1)
        redirect = client.get(path, secure=True)
        require(redirect.status_code == 302 and redirect.url == "/accounts/login/?next=" + path)
        page = client.get(redirect.url, secure=True)
        require(page.status_code == 200 and b"H-17.pdf" not in page.content
                and v1.evidence_version.encode() not in page.content)
        login = client.post("/accounts/login/", {
            "username": OWNER, "password": password, "next": path,
            "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
        }, secure=True, HTTP_ORIGIN="https://localhost")
        require(login.status_code == 302 and login.url == path)
        detail = client.get(path, secure=True)
        require(detail.status_code == 200)
        require(b"H-17.pdf" in detail.content)
        require(v1.evidence_version.encode() in detail.content)
        require(b"Historical assessment" in detail.content)
    saved = client.post(path, {
        "assessment_id": 1, "expected_review_id": "", "state": "in_review", "reason": REASON,
        "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
    }, secure=True, HTTP_ORIGIN="https://localhost")
    require(saved.status_code == 302 and saved.url == path)
    review_check()
    print("Django client: valid, signed out and expired sessions, exact return to H-17 v1.")
    print("ORM: v1 decision, author, reason and UTC verified. v2 pending.")


def check_persistence(grant):
    """Race two fresh interpreters on the same owner file without any transport."""
    origin = "https://fictional.test.ts.net"
    raw = json.dumps(dict(grant, machine=os.uname().nodename, origin=origin,
                          text_sha256=digest(expected_text(origin).encode()))).encode()
    key = digest(raw)
    with tempfile.TemporaryDirectory() as scratch:
        folder = Path(scratch)
        (folder / "spent").mkdir(mode=0o700)
        for name, value in (("approval.json", raw), ("approved.sha256", key.encode())):
            path = folder / name
            path.write_bytes(value)
            path.chmod(0o600)
        require(owner_approval(folder, key)[0] == raw)
        code = """
import sys
from pathlib import Path
from tools.check_telegram_delivery import Blocked, consume
sys.stdin.read(1)
try:
    consume(Path(sys.argv[1]), sys.argv[2])
except Blocked:
    sys.exit(3)
"""
        candidates = [subprocess.Popen(
            [sys.executable, "-B", "-c", code, str(folder / "spent"), key], stdin=subprocess.PIPE,
        ) for _ in range(2)]
        for candidate in candidates:
            candidate.stdin.close()
        require(sorted(candidate.wait(timeout=10) for candidate in candidates) == [0, 3])
        try:
            owner_approval(folder, key)
        except Blocked as error:
            require(str(error) == "Already consumed. No resend.")
        else:
            raise Blocked("Replay after interruption accepted.")
        print("Independent processes: one durable claim, second blocked, restart blocked.")


def rehearse(password):
    from django.core.exceptions import ImproperlyConfigured
    from notifications.test_fixtures import DeliveryTransport
    from procrastinate.contrib.django.models import ProcrastinateJob

    require(str(LEDGER) in mount_points() and not TOKEN.exists())
    seed(password)
    with tempfile.TemporaryDirectory() as scratch:
        spent = LEDGER
        token = Path(scratch) / "fictional-token"
        grant = dict(
            d7_12=True, d7_13=True, bot_id=123, private_owner_chat=761298341,
            machine="fictional", mobile="fictional-phone", origin=FAKE_ORIGIN,
            tls="tailscale-serve-https", port=8001, maximum=1,
            start=(now() - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            end=(now() + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            text_sha256=digest(expected_text(FAKE_ORIGIN).encode()),
        )
        check_persistence(grant)
        for lost in (False, True):
            grant["private_owner_chat"] += int(lost)
            event = create_alert(grant["private_owner_chat"])
            raw = json.dumps(grant).encode()
            identifier = digest(raw)

            class Probe(DeliveryTransport):
                path = None

                def _respond(self, request):
                    require((spent / identifier).read_text().strip())
                    self.path = json.loads(request.content)["text"].splitlines()[-1].removeprefix(FAKE_ORIGIN)
                    return super()._respond(request)

            probe = Probe(lose_next_response=lost)

            def attempt(data, key):
                return send_once(event, data, key, "fictional", spent, token, mock=probe)

            if not lost:
                try:
                    attempt(raw, identifier)
                except ImproperlyConfigured:
                    require(not event.attempts.exists() and not (spent / identifier).exists())
                else:
                    raise Blocked("Missing credential accepted.")
                token.write_text("123:fictional_only")
                for change in ({"maximum": True}, {"d7_12": False}, {"d7_13": False},
                               {"end": grant["start"]}, {"text_sha256": "0" * 64},
                               {"bot_id": 999}, {"private_owner_chat": 1}, {"origin": "http://localhost"}):
                    bad = json.dumps({**grant, **change}).encode()
                    try:
                        attempt(bad, digest(bad))
                    except Blocked:
                        require(not (spent / digest(bad)).exists())
                    else:
                        raise Blocked("Invalid approval accepted.")
                try:
                    attempt(raw + b" ", identifier)
                except Blocked:
                    require(not event.attempts.exists() and probe.attempts == 0)
                else:
                    raise Blocked("Changed approval accepted.")
                print("Missing credential and invalid approvals (including expired): zero requests.")
            status = attempt(raw, identifier)
            require(status == ("uncertain" if lost else "sent") and probe.path == DETAIL)
            receipt = event.attempts.get()
            require((receipt.error_code, receipt.message_id) == (("timeout", None) if lost else ("", 1)))
            try:
                attempt(raw, identifier)
            except Blocked as error:
                require(str(error) == "Already consumed. No resend.")
            else:
                raise Blocked("Replay accepted.")
            require(probe.attempts == 1 and event.attempts.count() == 1)
            print(f"Mock {status}: one request, receipt={not lost}, replay blocked.")
            if not lost:
                delivered_path = probe.path
        require(not ProcrastinateJob.objects.exists())
        local_walkthrough(delivered_path, password)


def container_step():
    """Only invoked in the one-shot Compose worker. Private inputs arrive on stdin."""
    require(sys.version_info[:3] == (3, 14, 10))
    for package, expected in (("django", "5.2.19"), ("psycopg", "3.3.9"), ("httpx", "0.29.0"),
                              ("procrastinate", "3.12.0"), ("cryptography", "50.0.2")):
        require(version(package) == expected)
    data = json.load(sys.stdin)
    action = data["action"]
    if action in ("dry", "replay"):
        # Docker Desktop also exposes dormant tunnel interfaces in network_mode none.
        require(len(Path("/proc/net/route").read_text().splitlines()) == 1)
        for _, name in socket.if_nameindex():
            if name != "lo":
                require(not int(Path("/sys/class/net", name, "flags").read_text(), 16) & 1)

        def offline(event, args):
            if event == "socket.getaddrinfo" or (event == "socket.connect" and args[0].family != socket.AF_UNIX):
                raise Blocked("Unexpected network access.")

        sys.addaudithook(offline)
    os.environ["DJANGO_SETTINGS_MODULE"] = "vampamax.settings"
    import django
    django.setup()
    from django.conf import settings
    from django.contrib.sessions.models import Session
    from django.db import connection

    require(not settings.TELEGRAM_REAL_ENABLED and not settings.INVENTORY_REAL_ENABLED)
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_database(), current_user, system_identifier::text, "
                       "inet_server_addr() IS NULL, current_setting('server_version_num') FROM pg_control_system()")
        require(cursor.fetchone() == ("vampamax", "vampamax", data["cluster"], True, "180007"))
    if action == "dry":
        print("Verified pinned runtime and PostgreSQL 18.7 via private socket. Network disabled.")
        rehearse(secrets.token_urlsafe(32))
    elif action == "replay":
        markers = list(LEDGER.iterdir())
        require(len(markers) == 2 and str(LEDGER) in mount_points())
        for marker in markers:
            try:
                consume(LEDGER, marker.name)
            except Blocked as error:
                require(str(error) == "Already consumed. No resend.")
            else:
                raise Blocked("Replay in a fresh container accepted.")
        print("Fresh sender container: both IDs still spent.")
    elif action == "seed":
        seed(data["password"])
    elif action == "send":
        require(Session.objects.get(expire_date__gt=now()).get_decoded().get("_auth_user_id") == "1")
        raw = data["approval"].encode()
        key, machine = data["identifier"], data["machine"]
        grant = validate(raw, key, machine, dry=False)
        event = create_alert(grant["private_owner_chat"])
        status = send_once(event, raw, key, machine, LEDGER, TOKEN)
        print(status)
    elif action == "expire":
        session = Session.objects.get(expire_date__gt=now())
        require(session.get_decoded().get("_auth_user_id") == "1")
        session.expire_date = now() - timedelta(seconds=1)
        session.save(update_fields=["expire_date"])
    elif action == "verify":
        review_check()
    else:
        raise Blocked("Invalid action.")


def mobile_app():
    """Gunicorn factory for the disposable, loopback-only Serve backend."""
    from vampamax.wsgi import application
    from django.conf import settings

    host = os.environ["CHECK_MOBILE_HOST"]
    require(host.endswith(".ts.net") and not settings.TELEGRAM_SENDER)
    settings.ALLOWED_HOSTS = [host]
    settings.SESSION_COOKIE_SECURE = settings.CSRF_COOKIE_SECURE = True
    settings.CSRF_TRUSTED_ORIGINS = ["https://" + host]
    return application


def command(*args, env=None, data=None, timeout=90, phase=None):
    result = subprocess.run(
        ["docker", *args], cwd=ROOT, env=env, input=data or "", text=True,
        capture_output=True, timeout=timeout,
    )
    if result.returncode:
        # Never echo Docker arguments, private paths, HTTP errors or container tracebacks.
        trace = re.findall(r'File "/app/([a-zA-Z0-9_/]+\.py)", line (\d+)', result.stderr)
        location = "".join(" at %s line %s" % frame for frame in trace[-4:])
        raise Blocked("Docker command failed during " + (phase or args[0]) + location + ".")
    return result.stdout.strip()


def runtime_image(dry):
    """Reuse dependencies only. Never pull, build or execute the old checkout."""
    images = ["vampamax-web:latest"]
    if dry:
        images = command("image", "ls", "--filter", "reference=vampamax*-web:latest",
                         "--filter", "label=com.docker.compose.service=web", "--format", "{{.ID}}").splitlines()
    expected = [digest((ROOT / name).read_bytes()) for name in ("uv.lock", "pyproject.toml")]
    for image in dict.fromkeys(images):
        hashes = command("run", "--pull=never", "--network=none", "--rm", "--entrypoint",
                         "sha256sum", image, "uv.lock", "pyproject.toml")
        if [line.split()[0] for line in hashes.splitlines()] == expected:
            return command("image", "inspect", "--format", "{{.Id}}", image)
    raise Blocked("A local VampaMax Compose web image matching the lockfile is required.")


def confirm(prompt, end):
    print(prompt + " Type YES to continue.", flush=True)
    ready, _, _ = select.select([sys.stdin], [], [], max(0, (end - now()).total_seconds()))
    require(ready and sys.stdin.readline().strip() == "YES" and now() < end, "Stopped at physical checkpoint.")


def project(scratch, folder, identifier):
    dry = identifier is None
    grant = None
    if not dry:
        _, grant = owner_approval(folder, identifier)
        require(sys.stdin.isatty(), "An attended physical test is required.")
        private_path(folder / "telegram_token")
        password = private_path(folder / "mobile_password").read_text().strip()
        require(len(password) >= 24)
    name = "vampamax-stage729-" + uuid4().hex
    require(os.environ.get("DOCKER_HOST", "unix://").startswith("unix://")
            and command("context", "inspect", "--format", "{{.Endpoints.docker.Host}}").startswith("unix://"),
            "A local Docker socket is required.")
    image = runtime_image(dry)
    spent = (scratch if dry else folder) / "spent"
    if dry:
        spent.mkdir(mode=0o700)
    for key in ("django_secret_key", "postgres_password", "credentials_master_key"):
        path = scratch / key
        path.write_bytes(base64.urlsafe_b64encode(secrets.token_bytes(32)))
        path.chmod(0o444)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COMPOSE_", "VAMPAMAX_", "TELEGRAM_"))}
    env["VAMPAMAX_SECRETS_DIR"] = str(scratch)
    mounts = [f"{ROOT / source}:/app/{source}:ro" for source in (
        "accounts", "analysis", "companies", "content", "inbox", "inventory", "jobs",
        "notifications", "templates", "vampamax", "manage.py", "tools/check_telegram_delivery.py",
    )]
    app = {"image": image, "pull_policy": "never", "volumes": mounts, "logging": {"driver": "none"}}
    web = dict(app)
    if not dry:
        web.update(network_mode="bridge", ports=[f"127.0.0.1:{grant['port']}:8000"],
                   environment={"CHECK_MOBILE_HOST": grant["origin"][8:]},
                   command=["gunicorn", "--no-control-socket", "--bind", "0.0.0.0:8000",
                            "tools.check_telegram_delivery:mobile_app()"])
    override = scratch / "check.json"
    override.write_text(json.dumps({"services": {
        "web": web, "worker": {**app, "network_mode": "none" if dry else "bridge"},
    }}))

    def compose(*args, data=None, phase=None):
        return command("compose", "--env-file", "/dev/null", "-p", name, "-f", "compose.yaml",
                       "-f", "compose.stage2-smoke.yaml", "-f", str(override), *args, data=data, env=env,
                       phase=phase or args[0])

    def verify():
        config = json.loads(compose("config", "--format", "json"))
        require(config["name"] == name and set(config["services"]) == {"db", "web", "worker"})
        for key, volume in config["volumes"].items():
            require(not volume.get("external") and volume["name"] == f"{name}_{key}")
        for key, service in config["services"].items():
            require(service["network_mode"] == ("none" if dry or key == "db" else "bridge"))
            require(not service.get("container_name"))
            if dry or key != "web":
                require(not service.get("ports"))
            else:
                port, = service["ports"]
                require((port["host_ip"], int(port["published"]), port["target"]) ==
                        ("127.0.0.1", grant["port"], 8000))
        for key, definition in config["secrets"].items():
            expected = Path("/dev/null") if key == "telegram_token" else scratch / key
            require(Path(definition["file"]) == expected)

    def empty():
        label = "label=com.docker.compose.project=" + name
        require(not command("ps", "-aq", "--filter", label)
                and not command("volume", "ls", "-q", "--filter", "name=^" + name + "_")
                and not command("network", "ls", "-q", "--filter", label), "Project not empty.")

    def step(action, **fields):
        options = []
        if action in ("dry", "replay", "send"):
            require(dry == (action != "send"))
            options = ["--user", f"{os.getuid()}:{os.getgid()}",
                       "-v", f"{spent}:{LEDGER}"]
            if not dry:
                private_path(folder / "telegram_token")
                options.extend(["-v", f"{folder / 'telegram_token'}:{TOKEN}:ro"])
        return compose("run", "--rm", "--no-deps", "-T", *options, "worker", "python", "-B", "-c",
                       "from tools.check_telegram_delivery import container_step; container_step()",
                       data=json.dumps(dict(action=action, cluster=cluster, **fields)), phase=action)

    verify()
    empty()
    print("Validated disposable Compose scope. Starting isolated PostgreSQL.", flush=True)
    try:
        compose("up", "-d", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "60", "db")
        db = compose("ps", "-q", "db")
        info = json.loads(command("inspect", db))[0]
        require(info["Config"]["Labels"]["com.docker.compose.project"] == name
                and info["HostConfig"]["NetworkMode"] == "none"
                and any(m["Destination"] == "/var/lib/postgresql" and m["Name"] == name + "_postgres_data"
                        for m in info["Mounts"]))
        cluster = compose("exec", "-T", "db", "psql", "-XAt", "-U", "vampamax", "-d", "vampamax",
                          "-c", "SELECT system_identifier FROM pg_control_system()")
        require(cluster.isdecimal())
        compose("run", "--rm", "--no-deps", "-T", "worker", "python", "manage.py",
                "migrate", "--noinput", "--verbosity", "0", phase="migration")
        if dry:
            print(step("dry"))
            require({p.read_text().splitlines()[1].split(" ", 1)[1] for p in spent.iterdir()} ==
                    {"sent receipt=True", "uncertain receipt=False"})
            print(step("replay"))
        else:
            step("seed", password=password)
            owner_approval(folder, identifier)
            compose("up", "-d", "--no-build", "--pull", "never", "--no-deps", "web")
            require(compose("port", "web", "8000") == f"127.0.0.1:{grant['port']}")
            end = utc_time(grant["end"])
            confirm("Verify private Serve only, correct TLS, phone login and rollback plan.", end)
            raw, _ = owner_approval(folder, identifier)
            status = step("send", approval=raw.decode(), identifier=identifier, machine=os.uname().nodename)
            require(status in ("sent", "uncertain", "failed", "retry_wait"))
            print("One-shot delivery status", status, flush=True)
            require(status == "sent", "No confirmed receipt. Do not retry.")
            confirm("Confirm the Telegram link opens historical H-17 v1 with a valid session.", end)
            confirm("Sign out, reopen the link, verify privacy and sign back in to v1.", end)
            step("expire")
            confirm("Reopen after expiry, sign in, check v1 and save the agreed review.", end)
            step("verify")
            print("Owner confirmed physical steps. ORM verified v1 review and v2 pending.")
    finally:
        if not dry:
            print("Remove only the temporary Serve route and verify the previous configuration.", flush=True)
        verify()
        compose("down", "--volumes", "--timeout", "5")
        empty()
        print("Cleanup verified: disposable containers, networks and volumes removed.")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Networkless Compose rehearsal")
    mode.add_argument("--run-approved", metavar="ID", help="Attended one-shot owner approval fingerprint")
    args = parser.parse_args()
    # HOME and the checkout location must not select a new ledger on replay.
    folder = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".vampamax" / "telegram-729"

    def stop(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    try:
        with tempfile.TemporaryDirectory(prefix="vampamax-729-") as directory:
            project(Path(directory).resolve(), folder, args.run_approved)
    except Blocked as error:
        sys.exit(str(error))
    except (Exception, KeyboardInterrupt):
        sys.exit("Check interrupted or invalid private configuration. No automatic retry.")


if __name__ == "__main__":
    main()
