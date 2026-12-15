import json
import time

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connections
from procrastinate.contrib.django.models import ProcrastinateEvent, ProcrastinateJob

from jobs.models import Job
from jobs.tasks import LOCAL_RESULT, record_local_result


class Command(BaseCommand):
    help = "Report a local test job and its Procrastinate state as JSON."

    def add_arguments(self, parser):
        parser.add_argument("--job-id", type=int, required=True)
        parser.add_argument("--queue-id", type=int)
        parser.add_argument("--lock-holder-pid", type=int)
        parser.add_argument("--wait-for", choices=("blocked", "unblocked", "succeeded"))
        parser.add_argument("--timeout", type=int, default=45)

    def handle(self, *args, **options):
        timeout = options["timeout"]
        if timeout <= 0:
            raise CommandError("--timeout must be positive.")

        job_id = options["job_id"]
        queue_id = options["queue_id"]
        blocker_pid = options["lock_holder_pid"]
        target = options["wait_for"]
        if target in {"blocked", "unblocked"} and blocker_pid is None:
            raise CommandError("--lock-holder-pid is required to wait for lock activity.")
        deadline = time.monotonic() + timeout

        while True:
            state = self.observe(job_id, blocker_pid)
            output = json.dumps(state, sort_keys=True)
            if queue_id is not None and state["queue_id"] != queue_id:
                raise CommandError(f"Expected queue row {queue_id}. Last state {output}")

            reached = {
                "blocked": state["status"] == "doing" and state["blocked"],
                "unblocked": state["status"] == "doing" and not state["blocked"],
                "succeeded": state["status"] == "succeeded",
            }
            if not target or reached[target]:
                self.stdout.write(output)
                return

            if state["status"] in {"succeeded", "failed", "cancelled", "aborted"}:
                raise CommandError(f"Job cannot reach {target}. Last state {output}")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CommandError(f"Timed out waiting for {target}. Last state {output}")
            time.sleep(min(0.25, remaining))

    def observe(self, job_id, blocker_pid):
        using = settings.PROCRASTINATE_DATABASE_ALIAS
        jobs = Job.objects.using(using)
        # Read the queue state first. A successful worker has already committed the result.
        try:
            queued = ProcrastinateJob.objects.using(using).get(
                task_name=record_local_result.name, args={"job_id": job_id}
            )
            job = jobs.get(pk=job_id)
        except (Job.DoesNotExist, ProcrastinateJob.DoesNotExist):
            raise CommandError(f"Missing application or queue row for job {job_id}.") from None
        except ProcrastinateJob.MultipleObjectsReturned:
            raise CommandError(f"Multiple queue rows for job {job_id}.") from None

        blocked = False
        if blocker_pid is not None and queued.status == "doing":
            with connections[using].cursor() as cursor:
                cursor.execute(
                    "SELECT EXISTS (SELECT 1 FROM pg_stat_activity "
                    "WHERE datname = current_database() AND wait_event_type = 'Lock' "
                    "AND %s = ANY(pg_blocking_pids(pid)))",
                    [blocker_pid],
                )
                blocked = cursor.fetchone()[0]

        return {
            "job_id": job.pk,
            "queue_id": queued.pk,
            "status": queued.status,
            "worker_id": queued.worker_id,
            "blocked": blocked,
            "result_count": jobs.filter(company_id=job.company_id).exclude(result="").count(),
            "expected_result": job.result == LOCAL_RESULT,
            "retry_events": ProcrastinateEvent.objects.using(using).filter(
                job_id=queued.pk, type="deferred_for_retry"
            ).count(),
        }
