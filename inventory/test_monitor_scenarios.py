from collections import Counter
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from unittest.mock import patch

from asgiref.sync import async_to_sync
from django.conf import settings
from django.db import connection
from django.db.models.functions import Now
from django.test import TransactionTestCase, override_settings
import httpx
from procrastinate.contrib.django import app
from procrastinate.contrib.django.models import ProcrastinateJob, ProcrastinateWorker
from procrastinate.jobs import Status

from companies.credentials import encrypt_credential
from jobs.testing import clean_created_queue_rows_after_test

from companies.models import Company, CompanyQuery, CompanySourceCredential, Source
from jobs.recovery import recover_local_jobs

from . import tasks
from .changes import ChangeKind
from .connectors import grayhatwarfare
from .models import (
    AbsenceComparison,
    MetadataAccount,
    MonitorParticipation,
    MonitorParticipationStatus,
    QueryAbsence,
    Resource,
    SearchCoverage,
    SearchRunOrigin,
    SearchRunStatus,
)


FIXTURE = Path(__file__).with_name("fixtures") / "monitor_cycles.json"


@override_settings(
    INVENTORY_REAL_ENABLED=False,
    INVENTORY_APPROVED_SCOPE="",
    INVENTORY_PAGE_READER=None,
    MONITOR_TICK_BATCH_SIZE=50,
)
class MonitorScenarioTests(TransactionTestCase):
    def setUp(self):
        clean_created_queue_rows_after_test(self)
        self.fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.clock = self.enterContext(patch("inventory.tasks.timezone.now"))
        self.clock.return_value = datetime(2027, 1, 30, tzinfo=UTC)
        self.sources = {}
        self.scopes = {}
        self.run_queries = {}
        self.responses = {}
        self.requests = []
        self.addCleanup(self.delete_queue_jobs)

        for key, fixture in self.fixture.items():
            first_due = datetime.fromisoformat(fixture["first_due_at"])
            company = Company.objects.create(
                name=fixture["name"],
                monitoring_interval=fixture["interval"],
                time_zone="UTC",
                monitor_active=True,
                monitor_anchor_day=first_due.day,
                monitor_anchor_time=first_due.time(),
                monitor_next_due_at=first_due,
            )
            source = company.sources.create(source=Source.GRAYHATWARFARE, enabled=True)
            query = source.queries.create(
                kind=CompanyQuery.Kind.LITERAL, original_text=fixture["original_query"], enabled=True,
            )
            ciphertext = encrypt_credential(self.token(key))
            CompanySourceCredential.objects.create(company_source=source, ciphertext=ciphertext)
            MetadataAccount.objects.create(
                provider=source.source, alias=fixture["account_alias"], monthly_limit=32,
            )
            self.sources[key] = source
            self.scopes[key] = {
                "company_id": company.pk,
                "company_query_id": query.pk,
                "account_alias": fixture["account_alias"],
                "credential_sha256": sha256(ciphertext).hexdigest(),
                "effective_query": fixture["effective_query"],
                "storage_type": "aws",
                "bucket": fixture["bucket"],
                "path": f"Public/{fixture['effective_query']}",
                "bucket_filter": fixture["bucket_filter"],
                "page_limit": fixture["page_limit"],
                "max_offset": 1,
                "max_requests": 2,
            }

        self.live_transport = self.enterContext(patch.object(
            httpx.HTTPTransport, "handle_request",
            side_effect=AssertionError("External HTTP is forbidden in the monitor scenario."),
        ))
        self.read_page = grayhatwarfare.read_page
        self.enterContext(patch.object(grayhatwarfare, "read_page", side_effect=self.read_fixture_page))
        self.worker_id = self.register_worker()

    @staticmethod
    def token(key):
        return f"fictitious-monitor-token-{key}"

    @staticmethod
    def delete_queue_jobs():
        with connection.cursor() as cursor:
            cursor.execute(
                "DELETE FROM procrastinate_jobs WHERE task_name = %s", [tasks.run_search_page.name]
            )

    def register_worker(self):
        worker_id = async_to_sync(app.job_manager.register_worker)()
        self.addCleanup(async_to_sync(app.job_manager.unregister_worker), worker_id)
        return worker_id

    @staticmethod
    def fetch_job(worker_id):
        return async_to_sync(app.job_manager.fetch_job)(
            queues=[tasks.run_search_page.queue], worker_id=worker_id,
        )

    def claim_delivery(self, worker_id, run_id, *, position, request_count):
        job = self.fetch_job(worker_id)
        self.assertIsNotNone(job, f"No delivery for run {run_id} at {self.clock.return_value.isoformat()}")
        queued = ProcrastinateJob.objects.get(pk=job.id)
        self.assertEqual(queued.status, "doing")
        self.assertEqual(queued.args, {
            "search_run_id": run_id,
            "query_id": self.run_queries[run_id],
            "expected_position": position,
            "expected_request_count": request_count,
        })
        return job, queued.args

    def execute(self, args):
        # The scheduled worker uses the metadata gate. Enable it solely for the
        # fixture call, with the mock and the failing default transport in place.
        with override_settings(
            INVENTORY_REAL_ENABLED=True, INVENTORY_APPROVED_SCOPE=json.dumps(list(self.scopes.values())),
        ):
            tasks.run_search_page(**args)

    def complete_delivery(self, run_id, *, position=0, request_count=0):
        job, args = self.claim_delivery(
            self.worker_id, run_id, position=position, request_count=request_count,
        )
        self.execute(args)
        async_to_sync(app.job_manager.finish_job)(job, Status.SUCCEEDED, delete_job=False)
        return args

    def read_fixture_page(self, request, *, token, limit, buckets, expected_storage):
        key = next(key for key in self.scopes if token == self.token(key))
        scope = self.scopes[key]
        self.assertEqual(
            (request.source_id, request.effective_query, buckets, limit),
            (Source.GRAYHATWARFARE, scope["effective_query"], scope["bucket_filter"], scope["page_limit"]),
        )
        self.assertEqual(
            (expected_storage.storage_type, expected_storage.bucket, expected_storage.path),
            (scope["storage_type"], scope["bucket"], scope["path"]),
        )
        # The live gate approves one exact object. The fictional response scope
        # models a public folder so pagination can return distinct fixture objects.
        payload = self.fixture[key]["pages"][self.responses.pop((key, request.position))]
        for row in payload["files"]:
            self.assertEqual((row["type"], row["bucket"]), ("aws", scope["bucket"]))
            self.assertTrue(row["fullPath"].startswith("Public/"))
        transport = httpx.MockTransport(
            lambda http_request: self.respond(key, request.position, payload, http_request),
        )
        return self.read_page(request, token=token, limit=limit, buckets=buckets, transport=transport)

    def respond(self, key, position, payload, request):
        scope = self.scopes[key]
        self.assertEqual(
            (request.method, request.url.scheme, request.url.host, request.url.path),
            ("GET", "https", "buckets.grayhatwarfare.com", "/api/v2/files"),
        )
        self.assertEqual(dict(request.url.params), {
            "keywords": scope["effective_query"],
            "buckets": scope["bucket_filter"],
            "start": str(position),
            "limit": str(scope["page_limit"]),
        })
        self.assertEqual(request.headers["Authorization"], f"Bearer {self.token(key)}")
        self.requests.append((key, position, self.clock.return_value))
        return httpx.Response(200, json=payload)

    def tick(self, at):
        self.assertGreaterEqual(at, self.clock.return_value)
        self.clock.return_value = at
        tasks.monitor_tick(timestamp=int(at.timestamp()))

    def scheduled_run(self, key, at):
        source = self.sources[key]
        participation = MonitorParticipation.objects.get(cycle__company=source.company, cycle__due_at=at)
        self.assertEqual(participation.company_source_id, source.pk)
        self.assertEqual(participation.status, MonitorParticipationStatus.STARTED)
        run = participation.search_run
        self.assertEqual(run.company_source_id, source.pk)
        self.assertEqual(run.origin, SearchRunOrigin.SCHEDULED)
        query = run.queries.get()
        self.assertEqual(
            (query.company_query_id, query.original_text, query.effective_query),
            (
                self.scopes[key]["company_query_id"], self.fixture[key]["original_query"],
                self.fixture[key]["effective_query"],
            ),
        )
        self.run_queries[run.pk] = query.pk
        return run

    def assert_checkpoint(self, run, status, coverage, position, pages, references, requests):
        run.refresh_from_db()
        query = run.queries.get()
        self.assertEqual((run.status, run.coverage, run.request_count), (status, coverage, requests))
        self.assertEqual(
            (query.coverage, query.position, query.pages_processed, query.reference_count),
            (coverage, position, pages, references),
        )
        return query

    def assert_provenance(self, observation, row):
        provenance = observation.provenance
        self.assertEqual(
            (observation.resource.bucket, observation.resource.path, observation.name),
            (row["bucket"], row["fullPath"], row["filename"]),
        )
        self.assertEqual(
            (provenance.provider_id, provenance.provider_bucket_id, provenance.url),
            (row["id"], row["bucketId"], row["url"]),
        )
        self.assertIsNone(observation.published_at)

    def assert_daily_changes(self, baseline, current, at):
        previous = baseline.queries.get()
        observations = {
            observation.name: observation for observation in current.queries.get().observations.all()
        }
        self.assertEqual(set(observations), {"Horarios.txt", "Contacto.txt", "Visitas.txt"})
        for row in self.fixture["orla"]["pages"]["updated"]["files"]:
            observation = observations[row["filename"]]
            self.assert_provenance(observation, row)
            self.assertEqual(observation.observed_at, at)

        repeat = observations["Horarios.txt"].resource_change
        prior_hours = previous.observations.get(name="Horarios.txt")
        self.assertEqual(
            (repeat.kind, repeat.previous_observation_id, repeat.differing_fields),
            (ChangeKind.REPEAT, prior_hours.pk, []),
        )
        self.assertEqual(repeat.resource_id, prior_hours.resource_id)
        self.assertEqual(repeat.resource.last_observed_at, at)
        self.assertIsNone(repeat.resource.last_relevant_change_at)

        changed = observations["Contacto.txt"].resource_change
        prior_contact = previous.observations.get(name="Contacto.txt")
        self.assertEqual(
            (changed.kind, changed.previous_observation_id, changed.differing_fields),
            (ChangeKind.RELEVANT_CHANGE, prior_contact.pk, ["size_bytes", "modified_at"]),
        )
        self.assertEqual(changed.resource_id, prior_contact.resource_id)
        self.assertEqual((prior_contact.size_bytes, changed.observation.size_bytes), (100, 120))
        self.assertEqual(prior_contact.modified_at, datetime(2027, 1, 10, tzinfo=UTC))
        self.assertEqual(changed.observation.modified_at, datetime(2027, 1, 11, tzinfo=UTC))
        self.assertEqual(changed.resource.last_relevant_change_at, at)

        novelty = observations["Visitas.txt"].resource_change
        self.assertEqual((novelty.kind, novelty.previous_observation_id), (ChangeKind.NEW, None))
        self.assertEqual(novelty.resource.first_detected_at, at)

    def test_scheduled_companies_preserve_checkpoints_and_compare_completed_coverage(self):
        january = datetime(2027, 1, 31, 9, tzinfo=UTC)
        february = datetime(2027, 2, 28, 9, tzinfo=UTC)
        march = datetime(2027, 3, 31, 9, tzinfo=UTC)
        daily_dates = [january.replace(hour=15) + timedelta(days=index) for index in range(60)]
        self.tick(january - timedelta(seconds=1))
        self.assertFalse(MonitorParticipation.objects.exists())
        self.assertIsNone(self.fetch_job(self.worker_id))
        monthly_dates = [january, february, march]
        for at in sorted(monthly_dates + daily_dates):
            self.tick(at)
            if at in monthly_dates:
                self.process_monthly_due(at, january, february)
            else:
                self.process_daily_due(at, daily_dates[0])
                if at.date() == february.date():
                    self.recover_monthly_continuation(at)

        self.tick(daily_dates[-1])
        for key, dates, next_due in (
            ("bruma", monthly_dates, datetime(2027, 4, 30, 9, tzinfo=UTC)),
            ("orla", daily_dates, datetime(2027, 4, 1, 15, tzinfo=UTC)),
        ):
            company = self.sources[key].company
            company.refresh_from_db()
            self.assertEqual(list(company.monitor_cycles.order_by("due_at").values_list("due_at", flat=True)), dates)
            self.assertEqual(company.monitor_next_due_at, next_due)
            self.assertEqual(self.sources[key].search_runs.count(), len(dates))

        self.assertEqual(MonitorParticipation.objects.count(), 63)
        self.assertEqual(
            ProcrastinateJob.objects.filter(task_name=tasks.run_search_page.name, status="succeeded").count(),
            64,
        )
        self.assertEqual(Counter((key, position) for key, position, _ in self.requests), {
            ("bruma", 0): 3, ("bruma", 1): 1, ("orla", 0): 60,
        })
        self.assertFalse(self.responses)
        self.assertIsNone(self.fetch_job(self.worker_id))
        self.live_transport.assert_not_called()

    def process_monthly_due(self, at, january, february):
        run = self.scheduled_run("bruma", at)
        if at == january:
            self.responses["bruma", 0] = "baseline"
            self.complete_delivery(run.pk)
            self.monthly_baseline = self.assert_checkpoint(
                run, SearchRunStatus.COMPLETED, SearchCoverage.COMPLETE, None, 1, 1, 1,
            )
            self.missing = self.monthly_baseline.observations.get(name="Ficha-17.txt")
            self.assert_provenance(self.missing, self.fixture["bruma"]["pages"]["baseline"]["files"][0])
            return
        if at == february:
            self.responses["bruma", 0] = "first"
            self.complete_delivery(run.pk)
            self.interrupted_worker = self.register_worker()
            self.interrupted_job, _ = self.claim_delivery(
                self.interrupted_worker, run.pk, position=1, request_count=1,
            )
            self.interrupted_run = run
            self.interrupted_cycle = run.monitor_participation.cycle_id
            connection.close()
            self.assert_monthly_partial()
            return

        resource_ids = set(Resource.objects.filter(company_source=self.sources["bruma"]).values_list("pk", flat=True))
        self.scopes["bruma"]["bucket_filter"] = self.fixture["bruma"]["alternate_filter"]
        self.responses["bruma", 0] = "empty"
        args = self.complete_delivery(run.pk)
        self.execute(args)
        empty = self.assert_checkpoint(run, SearchRunStatus.COMPLETED, SearchCoverage.EMPTY, None, 1, 0, 1)
        self.assertEqual(empty.absence_comparison, AbsenceComparison.INSUFFICIENT)
        previous = self.interrupted_run.queries.get()
        self.assertEqual(empty.comparison_query_id, previous.pk)
        self.assertTrue(empty.scope_fingerprint)
        self.assertNotEqual(empty.scope_fingerprint, previous.scope_fingerprint)
        self.assertFalse(empty.absences.exists())
        self.assertEqual(
            set(Resource.objects.filter(company_source=self.sources["bruma"]).values_list("pk", flat=True)),
            resource_ids,
        )
        self.assertEqual(QueryAbsence.objects.count(), 1)

    def process_daily_due(self, at, first_due):
        run = self.scheduled_run("orla", at)
        baseline = at == first_due
        self.responses["orla", 0] = "baseline" if baseline else "updated"
        args = self.complete_delivery(run.pk)
        query = self.assert_checkpoint(
            run, SearchRunStatus.COMPLETED, SearchCoverage.COMPLETE, None, 1, 2 if baseline else 3, 1,
        )
        self.assertEqual(run.finished_at, at)
        if baseline:
            self.daily_baseline = run
        elif at == first_due + timedelta(days=1):
            self.execute(args)
            self.assert_daily_changes(self.daily_baseline, run, at)
            self.assertEqual(query.observations.count(), 3)

    def assert_monthly_partial(self):
        partial = self.assert_checkpoint(
            self.interrupted_run, SearchRunStatus.RUNNING, SearchCoverage.PARTIAL, 1, 1, 1, 1,
        )
        self.assertEqual(partial.pk, self.run_queries[self.interrupted_run.pk])
        observed = partial.observations.get()
        self.assertEqual(observed.name, "Ficha-21.txt")
        self.assertEqual(observed.observed_at, self.interrupted_run.monitor_participation.cycle.due_at)
        self.assertEqual(partial.absence_comparison, AbsenceComparison.PENDING)
        self.assertFalse(QueryAbsence.objects.exists())
        runs = self.sources["bruma"].search_runs.filter(status=SearchRunStatus.COMPLETED)
        self.assertEqual(runs.get().pk, self.monthly_baseline.search_run_id)
        self.missing.resource.refresh_from_db()
        self.assertEqual(self.missing.resource.last_observed_at, self.missing.observed_at)

    def recover_monthly_continuation(self, at):
        self.assert_monthly_partial()
        self.assertEqual(self.requests[-1], ("orla", 0, at))
        ProcrastinateWorker.objects.filter(pk=self.interrupted_worker).update(
            last_heartbeat=Now() - timedelta(seconds=settings.WORKER_STALLED_SECONDS + 60),
        )
        # Queue eligibility uses the database clock. Keep it independent of the
        # controlled inventory date when the recovery task reschedules the job.
        with connection.cursor() as cursor:
            cursor.execute("SELECT clock_timestamp()")
            queue_now = cursor.fetchone()[0]
        with patch("jobs.recovery.timezone.now", return_value=queue_now):
            async_to_sync(recover_local_jobs.func)(timestamp=int(at.timestamp()))

        recovered = ProcrastinateJob.objects.get(pk=self.interrupted_job.id)
        self.assertEqual((recovered.status, recovered.attempts), ("todo", 1))
        run = self.interrupted_run
        self.responses["bruma", 1] = "last"
        args = self.complete_delivery(run.pk, position=1, request_count=1)
        recovered.refresh_from_db()
        self.assertEqual(recovered.status, "succeeded")
        self.execute(args)

        current = self.assert_checkpoint(
            run, SearchRunStatus.COMPLETED, SearchCoverage.COMPLETE, None, 2, 2, 2,
        )
        self.assertEqual(run.monitor_participation.cycle_id, self.interrupted_cycle)
        self.assertEqual(current.pk, self.run_queries[run.pk])
        self.assertEqual(current.scope_fingerprint, self.monthly_baseline.scope_fingerprint)
        self.assertTrue(current.scope_fingerprint)
        self.assertEqual(current.absence_comparison, AbsenceComparison.COMPARABLE)
        self.assertEqual(current.comparison_query_id, self.monthly_baseline.pk)
        absent = current.absences.get()
        self.assertEqual((absent.previous_observation_id, absent.recorded_at), (self.missing.pk, at))
        self.assertEqual(self.requests[-1], ("bruma", 1, at))
        for page in ("first", "last"):
            row = self.fixture["bruma"]["pages"][page]["files"][0]
            observation = current.observations.get(name=row["filename"])
            self.assert_provenance(observation, row)
            self.assertEqual(observation.resource_change.kind, ChangeKind.NEW)
        self.assertEqual(current.observations.get(name="Ficha-22.txt").observed_at, at)
        self.assertEqual(current.observations.count(), 2)
        self.assertEqual(self.sources["bruma"].search_runs.count(), 2)
        self.assertEqual(Resource.objects.filter(company_source=self.sources["bruma"]).count(), 3)
        self.missing.resource.refresh_from_db()
        self.assertEqual(self.missing.resource.last_observed_at, self.missing.observed_at)
