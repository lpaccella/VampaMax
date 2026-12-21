"""Socket-only fixtures, worker and independent observer for the 7.27 rehearsal."""

import json
import os
import re
from collections import Counter
from datetime import timedelta
from pathlib import Path
from time import monotonic, sleep
from unittest.mock import patch

import httpx
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.db.models.functions import Now
from django.test import override_settings
from procrastinate.contrib.django import app
from procrastinate.contrib.django.models import (
    ProcrastinateEvent, ProcrastinateJob, ProcrastinateWorker,
)

from analysis.models import BudgetExhaustionEvent
from notifications import config, delivery, tasks
from notifications.models import (
    DeliveryResolution, EventKind, NotificationEvent, NotificationItem, NotificationPreferences,
)


CONTROL = Path("/run/notifications-smoke")
REQUESTS = Path("/run/notification-requests")
CASES = {EventKind.SUMMARY: "before", EventKind.ALERT: "possible", EventKind.BUDGET: "confirmed"}
CHAT = 761298341
HOST = "inbox.private.example"
TOKEN = "123:fictional_restart"


def require(condition, message):
    if not condition:
        raise CommandError(message)


def check_installation(worker):
    project = os.getenv("NOTIFICATIONS_SMOKE_PROJECT", "")
    require(
        re.fullmatch(r"vampamax-stage727-[a-f0-9]{12}", project)
        and connection.settings_dict["HOST"] == "/var/run/postgresql"
        and not settings.INVENTORY_REAL_ENABLED and not settings.INVENTORY_APPROVED_SCOPE
        and not settings.TELEGRAM_REAL_ENABLED and not settings.TELEGRAM_TOKEN_FILE
        and not settings.TELEGRAM_PRIVATE_ORIGIN and not settings.TELEGRAM_ALLOWED_HOST
        and settings.TELEGRAM_SENDER == worker
        and CONTROL.is_mount() and REQUESTS.is_file()
        and Path("/sys/class/net/lo").exists() and not any(
            flags.parent.name != "lo" and int(flags.read_text(), 16) & 1
            for flags in Path("/sys/class/net").glob("*/flags")
        ),
        "Expected the isolated notification smoke project with external access disabled.",
    )
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT current_database(), current_user, system_identifier,
                   extract(epoch FROM pg_postmaster_start_time()), inet_server_addr() IS NULL,
                   current_setting('server_version_num') FROM pg_control_system()
        """)
        db, user, cluster, started, private, version = cursor.fetchone()
    require(
        (db, user, private, version) == ("vampamax", "vampamax", True, "180007")
        and (CONTROL / "identity").read_text().strip() == f"{project}|{cluster}|{started}",
        "PostgreSQL does not match the disposable cluster.",
    )


@transaction.atomic
def seed():
    from inbox.test_fixtures import create_inbox_scenario
    from notifications.test_events import CUTOFF, activate

    require(not any(model.objects.exists() for model in (
        NotificationPreferences, NotificationEvent, ProcrastinateJob, ProcrastinateWorker,
    )) and not REQUESTS.read_bytes(), "Expected an unused smoke installation.")
    scenario = create_inbox_scenario()
    preferences = activate(NotificationPreferences(), CHAT)
    item = NotificationItem.record(preferences=preferences, assessment=scenario.h17_v2, alert=True)
    NotificationEvent.record_summary(
        preferences=preferences, local_date=CUTOFF.date(), cutoff_at=CUTOFF, items=[item],
    )
    episode = BudgetExhaustionEvent.objects.create(period=scenario.period)
    NotificationEvent.record_budget(preferences=preferences, exhaustion=episode)
    # Leave all three pending for the normal startup tick.


def events():
    rows = list(NotificationEvent.objects.order_by("pk"))
    require(Counter(row.kind for row in rows) == Counter(CASES.keys()), "Unexpected notification set.")
    return {CASES[row.kind]: row for row in rows}


def run_worker(timeout):
    event_cases = {event.pk: case for case, event in events().items()}
    armed = (CONTROL / "hold").exists()
    require(armed != (CONTROL / "before.json").exists(), "Missing or conflicting restart controls.")
    deliver = delivery._deliver

    def gate(case):
        if armed:
            # A separate PostgreSQL session observes each wait. Only SIGKILL
            # should release it. Never fall through to a send on timeout.
            with connection.cursor() as cursor:
                cursor.execute(f"SELECT pg_sleep(%s) /* notifications:{case} */", [4 * timeout + 30])
            raise RuntimeError("The notification gate expired.")

    def instrumented_delivery(event_id, _transport):
        case = event_cases[event_id]

        def respond(request):
            # Append every submission, including duplicates, before responding.
            # The observer counts the host journal even while this process is dead.
            with REQUESTS.open("a", encoding="ascii") as journal:
                journal.write(f"{event_id}\n")
                journal.flush()
                os.fsync(journal.fileno())
            if case == "possible":
                gate(case)
            return httpx.Response(200, json={"ok": True, "result": {"message_id": event_id + 7000}})

        if case == "before":
            # _claim commits the attempt and possible_send_at together.
            gate(case)
        result = deliver(event_id, httpx.MockTransport(respond))
        if case == "confirmed":
            gate(case)
        return result

    with (
        patch.object(httpx.HTTPTransport, "handle_request", side_effect=RuntimeError("Network disabled.")),
        patch.object(delivery, "_deliver", new=instrumented_delivery),
        patch.object(config, "_read_token", return_value=TOKEN),
        override_settings(TELEGRAM_REAL_ENABLED=True, TELEGRAM_ALLOWED_HOST=HOST,
                          TELEGRAM_PRIVATE_ORIGIN=f"https://{HOST}"),
        app.replace_connector(app.connector.get_worker_connector()),
        app.open(),
    ):
        app.run_worker(queues=["maintenance", "notifications"], concurrency=4)


def gates():
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT query FROM pg_stat_activity WHERE datname = current_database()
            AND state = 'active' AND wait_event = 'PgSleep' AND query LIKE %s
        """, ["%/* notifications:%"])
        return sorted(query.split("/* notifications:")[1].split()[0] for query, in cursor.fetchall())


def snapshot():
    records = events()
    counts = Counter(REQUESTS.read_text(encoding="ascii").splitlines())
    ids = {event.pk for event in records.values()}
    require(counts.keys() <= {str(pk) for pk in ids}, "Unexpected transport entry.")
    jobs = ProcrastinateJob.objects.filter(task_name=tasks.deliver_notification.name).order_by("pk")
    require(not ProcrastinateEvent.objects.filter(job_id__in=jobs, type="deferred_for_retry").exists(),
            "Generic retry of a delivery job.")
    queues = {pk: [] for pk in ids}
    for job in jobs:
        require(job.queue_name == "notifications" and isinstance(job.args, dict)
                and set(job.args) == {"event_id"} and type(job.args["event_id"]) is int
                and job.args["event_id"] in ids, "Unexpected delivery job or payload.")
        queues[job.args["event_id"]].append([job.pk, job.status, job.worker_id])
    require(not DeliveryResolution.objects.exists(), "Unexpected manual resolution.")
    state = {}
    for case, event in records.items():
        attempts = list(event.attempts.values(
            "id", "number", "result", "error_code", "message_id", "started_at",
            "possible_send_at", "finished_at", "next_retry_at",
        ))
        state[case] = {
            "event": event.pk, "status": event.status, "attempts": attempts,
            "requests": counts[str(event.pk)], "jobs": queues[event.pk],
        }
    return json.loads(json.dumps(state, default=str))


def live_worker(worker_id):
    return worker_id is not None and ProcrastinateWorker.objects.filter(
        pk=worker_id, last_heartbeat__gte=Now() - timedelta(seconds=settings.WORKER_STALLED_SECONDS),
    ).exists()


def wait_for(predicate, timeout, description):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if predicate():
            return
        sleep(0.15)
    raise CommandError(f"Timed out waiting for {description}.")


def check_effects(state, recovered):
    for case, row in state.items():
        pending = case == "before" and not recovered
        possible = case == "possible"
        status = "pending" if pending else "sent"
        if possible:
            status = "uncertain" if recovered else "sending"
        expected = 0 if pending else 1
        require(row["status"] == status and len(row["attempts"]) == row["requests"] == expected,
                f"Unexpected state, attempt count or request count for {case}.")
        if pending:
            continue
        attempt, = row["attempts"]
        result = "accepted"
        if possible:
            result = "uncertain" if recovered else "active"
        require(
            attempt["number"] == 1 and attempt["possible_send_at"] and attempt["next_retry_at"] is None
            and attempt["result"] == result and bool(attempt["finished_at"]) == (result != "active")
            and attempt["error_code"] == ("interrupted" if possible and recovered else "")
            and attempt["message_id"] == (None if possible else row["event"] + 7000),
            f"Missing or inconsistent delivery evidence for {case}.",
        )


def blocked(timeout):
    wait_for(lambda: gates() == sorted(CASES.values()), timeout, "three delivery barriers")
    state = snapshot()
    check_effects(state, recovered=False)
    workers = set()
    for row in state.values():
        require(len(row["jobs"]) == 1 and row["jobs"][0][1] == "doing", "Expected one running job.")
        workers.add(row["jobs"][0][2])
    require(len(workers) == 1 and live_worker(workers.pop()), "Expected a single live worker.")
    return state


def check_privacy():
    markers = (
        TOKEN, HOST, str(CHAT), "api.telegram.org", "Possible exposure", "Daily summary",
        "Analysis budget exhausted", settings.SECRET_KEY, connection.settings_dict["PASSWORD"],
        Path(settings.CREDENTIALS_MASTER_KEY_FILE).read_text().strip(),
    )
    with connection.cursor() as cursor:
        for table in ("procrastinate_jobs", "procrastinate_events", "notifications_notificationevent",
                      "notifications_deliveryattempt"):
            cursor.execute(f"SELECT row_to_json(r)::text FROM {table} r")
            for row, in cursor:
                require(not any(marker in row for marker in markers),
                        "Private transport data reached persistent storage.")


def verify_recovery(before, timeout):
    task = tasks.deliver_notification
    jobs = ProcrastinateJob.objects.filter(task_name=task.name)
    ticks = ProcrastinateJob.objects.filter(task_name=tasks.notification_tick.name, status="succeeded")
    wait_for(lambda: jobs.count() >= 4 and not jobs.filter(status__in=["todo", "doing"]).exists(),
             timeout, "automatic delivery recovery")
    state = snapshot()
    check_effects(state, recovered=True)
    statuses = {"confirmed": ["succeeded"], "possible": ["failed"], "before": ["failed", "succeeded"]}
    for case, row in state.items():
        original = before[case]
        require([job[1] for job in row["jobs"]] == statuses[case], f"Unexpected queue outcome for {case}.")
        require(row["event"] == original["event"] and row["jobs"][0][0] == original["jobs"][0][0],
                "The event or original job changed.")
    old_attempt, = before["possible"]["attempts"]
    new_attempt, = state["possible"]["attempts"]
    require(all(old_attempt[key] == new_attempt[key] for key in ("id", "started_at", "possible_send_at")),
            "The interrupted attempt was replaced.")
    require(state["confirmed"]["attempts"] == before["confirmed"]["attempts"], "The receipt changed.")
    worker = state["before"]["jobs"][-1][2]
    require(live_worker(worker) and worker != before["before"]["jobs"][0][2], "Missing new worker.")

    # Force real redelivery even for terminal events, then let recovery sweep twice more.
    for row in state.values():
        replay_id = task.defer(event_id=row["event"])
        row["jobs"].append([replay_id, "succeeded", worker])
    wait_for(lambda: jobs.filter(status="succeeded").count() >= 5, timeout, "three replay jobs")
    baseline = ticks.filter(worker_id=worker).count()
    wait_for(lambda: ticks.filter(worker_id=worker).count() >= baseline + 2, timeout, "two recovery ticks")
    require(snapshot() == state and live_worker(worker), "Replay or periodic recovery changed the evidence.")
    return state


class Command(BaseCommand):
    help = "Prepare, run or observe a disposable offline notification restart."

    def add_arguments(self, parser):
        parser.add_argument("phase", choices=("seed", "worker", "blocked", "interrupted", "recovered"))
        parser.add_argument("--timeout", type=int, default=45)

    def handle(self, *args, **options):
        phase, timeout = options["phase"], options["timeout"]
        require(timeout > 0, "A positive timeout is required.")
        check_installation(phase == "worker")
        if phase == "worker":
            run_worker(timeout)
            return
        if phase == "seed":
            seed()
            state = snapshot()
            require(all(row["status"] == "pending" and not row["attempts"] and not row["jobs"]
                        and not row["requests"] for row in state.values()), "Unexpected seed state.")
        elif phase == "blocked":
            state = blocked(timeout)
        else:
            before = json.loads((CONTROL / "before.json").read_text())
            if phase == "interrupted":
                wait_for(lambda: not gates(), timeout, "release of database sessions")
                state = snapshot()
                require(state == before, "Durable evidence changed after SIGKILL.")
            else:
                state = verify_recovery(before, timeout)
        check_privacy()
        return json.dumps(state, sort_keys=True)
