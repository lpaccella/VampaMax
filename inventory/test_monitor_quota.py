import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, time, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch

import httpx
import psycopg
from cryptography.fernet import Fernet
from django.db import connection, connections
from django.test import TransactionTestCase, override_settings
from procrastinate.contrib.django.models import ProcrastinateJob

from companies.credentials import encrypt_credential
from jobs.testing import clean_created_queue_rows_after_test

from companies.models import Company, CompanyQuery, CompanySourceCredential, Source

from . import tasks
from .models import MetadataAccount, MetadataMonthlyUsage, SearchRunOrigin, SearchRunStatus
from .services import resume_search, start_search


class MonitorQuotaTests(TransactionTestCase):
    now = datetime(2027, 2, 15, 9, tzinfo=UTC)
    february = date(2027, 2, 1)
    march = date(2027, 3, 1)

    def setUp(self):
        clean_created_queue_rows_after_test(self)
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        key_file = Path(scratch.name) / "key"
        key_file.write_bytes(Fernet.generate_key())
        self.enterContext(override_settings(CREDENTIALS_MASTER_KEY_FILE=str(key_file)))
        self.addCleanup(self.delete_queue_jobs)
        self.account = MetadataAccount.objects.create(
            provider=Source.GRAYHATWARFARE, alias="fixture-account", monthly_limit=2,
        )
        self.clock = self.enterContext(patch("inventory.tasks.timezone.now", return_value=self.now))
        self.scopes = {}
        self.observed_charges = []
        self.respond = lambda request: self.sample_response(request)
        client = httpx.Client
        self.enterContext(patch(
            "inventory.connectors.grayhatwarfare.httpx.Client",
            side_effect=lambda **options: client(**(
                options | {"transport": httpx.MockTransport(self.observe_request)}
            )),
        ))

    @staticmethod
    def delete_queue_jobs():
        with connection.cursor() as cursor:
            cursor.execute(
                "DELETE FROM procrastinate_jobs WHERE task_name = %s", [tasks.run_search_page.name]
            )

    def make_run(self, slug, *, origin=SearchRunOrigin.SCHEDULED, active=True, max_requests=8):
        company = Company.objects.create(
            name=slug, monitor_active=active, monitor_next_due_at=self.now,
            monitoring_interval=Company.MonitoringInterval.TWENTY_FOUR_HOURS, time_zone="UTC",
            monitor_anchor_day=15, monitor_anchor_time=time(9),
        )
        source = company.sources.create(source=Source.GRAYHATWARFARE, enabled=True)
        filename = f"{slug}.txt"
        query = source.queries.create(kind=CompanyQuery.Kind.LITERAL, original_text=filename, enabled=True)
        ciphertext = encrypt_credential(f"fictitious-token-for-{slug}")
        CompanySourceCredential.objects.create(company_source=source, ciphertext=ciphertext)
        self.scopes[slug] = {
            "company_id": company.pk, "company_query_id": query.pk, "account_alias": self.account.alias,
            "credential_sha256": sha256(ciphertext).hexdigest(),
            "effective_query": filename, "storage_type": "aws", "bucket": f"{slug}-fixture",
            "path": f"Guides/{filename}", "bucket_filter": f"{slug}.storage.example",
            "page_limit": 1, "max_offset": 1, "max_requests": max_requests,
        }
        return start_search(source.pk, origin=origin)

    def approved(self):
        # The connector runs through MockTransport in a container without network access.
        return override_settings(
            INVENTORY_REAL_ENABLED=True, INVENTORY_APPROVED_SCOPE=json.dumps(list(self.scopes.values())),
        )

    def observe_request(self, request):
        self.assertEqual(request.method, "GET")
        filename = request.url.params["keywords"]
        period = self.clock.return_value.astimezone(UTC).date().replace(day=1)
        with psycopg.connect(**connection.get_connection_params(), autocommit=True) as observer:
            with observer.cursor() as cursor:
                cursor.execute(
                    "SELECT request_count FROM inventory_metadatamonthlyusage "
                    "WHERE account_id = %s AND period_start = %s",
                    [self.account.pk, period],
                )
                monthly_charge = cursor.fetchone()[0]
                cursor.execute(
                    "SELECT run.request_count FROM inventory_searchrun run "
                    "JOIN inventory_searchrunquery query ON query.search_run_id = run.id "
                    "WHERE query.original_text = %s", [filename],
                )
                self.observed_charges.append((filename, monthly_charge, cursor.fetchone()[0]))
        return self.respond(request)

    def sample_response(self, request, *, total=1):
        filename = request.url.params["keywords"]
        scope = self.scopes[filename.removesuffix(".txt")]
        return httpx.Response(200, json={"meta": {"results": total}, "files": [{
            "filename": filename, "type": scope["storage_type"], "bucket": scope["bucket"],
            "fullPath": scope["path"], "url": "https://objects.example/fixture.txt",
        }]})

    @staticmethod
    def delivery(run):
        return ProcrastinateJob.objects.filter(
            task_name=tasks.run_search_page.name, args__search_run_id=run.pk,
        ).latest("pk")

    def assert_run(self, run, status, reason, charged):
        run.refresh_from_db()
        self.assertEqual((run.status, run.reason_code, run.request_count), (status, reason, charged))

    def test_two_companies_compete_for_last_unit_and_next_month_renews_budget(self):
        bruma, orla = self.make_run("bruma"), self.make_run("orla")
        self.clock.return_value = datetime(2027, 2, 28, 23, 59, tzinfo=UTC)
        MetadataMonthlyUsage.objects.create(account=self.account, period_start=self.february, request_count=1)
        barrier = Barrier(2)
        lock_account = tasks._lock_request_account

        def lock_together(*args, **kwargs):
            barrier.wait(timeout=5)
            return lock_account(*args, **kwargs)

        def deliver(args):
            try:
                tasks.run_search_page(**args)
            finally:
                connections.close_all()

        with self.approved():
            with (
                patch.object(tasks, "_lock_request_account", side_effect=lock_together),
                ThreadPoolExecutor(max_workers=2) as executor,
            ):
                contenders = [executor.submit(deliver, self.delivery(run).args) for run in (bruma, orla)]
                for contender in contenders:
                    contender.result(timeout=10)

            for run in (bruma, orla):
                run.refresh_from_db()
            winner, loser = sorted((bruma, orla), key=lambda run: -run.request_count)
            self.assert_run(winner, SearchRunStatus.COMPLETED, "", 1)
            self.assert_run(loser, SearchRunStatus.WAITING_RETRY, "account_quota_exhausted", 0)
            self.assertEqual(self.observed_charges, [(winner.queries.get().original_text, 2, 1)])
            retry = self.delivery(loser)
            self.assertEqual(retry.scheduled_at, datetime(2027, 3, 1, tzinfo=UTC))
            tasks.run_search_page(**retry.args)
            self.assertEqual(len(self.observed_charges), 1)

            self.clock.return_value = retry.scheduled_at
            tasks.run_search_page(**retry.args)
            self.assert_run(loser, SearchRunStatus.COMPLETED, "", 1)
            self.assertEqual(self.observed_charges[-1], (loser.queries.get().original_text, 1, 1))
        self.assertEqual(dict(self.account.usage.values_list("period_start", "request_count")), {
            self.february: 2, self.march: 1,
        })

    def test_interrupted_redelivery_is_charged_and_completed_redelivery_is_ignored(self):
        run = self.make_run("bruma")
        args = self.delivery(run).args

        def interrupt(_request):
            raise RuntimeError("Fixture delivery interrupted")

        with self.approved():
            self.respond = interrupt
            with self.assertRaisesRegex(RuntimeError, "delivery interrupted"):
                tasks.run_search_page(**args)
            self.respond = self.sample_response
            tasks.run_search_page(**args)
            tasks.run_search_page(**args)
        self.assert_run(run, SearchRunStatus.COMPLETED, "", 2)
        self.assertEqual(self.observed_charges, [("bruma.txt", 1, 1), ("bruma.txt", 2, 2)])

    def test_revocation_pauses_until_a_rotated_credential_matches_scope_on_the_same_account(self):
        run = self.make_run("bruma")
        self.respond = lambda request: httpx.Response(401)
        with self.approved():
            tasks.run_search_page(**self.delivery(run).args)
        self.assert_run(run, SearchRunStatus.PAUSED, "credential_rejected", 1)
        credential = run.company_source.credential
        credential.ciphertext = encrypt_credential("rotated-fictitious-token")
        credential.save(update_fields=["ciphertext"])
        self.assertTrue(resume_search(run.pk))
        with self.approved():
            tasks.run_search_page(**self.delivery(run).args)
        self.assert_run(run, SearchRunStatus.PAUSED, "access_denied", 1)

        self.scopes["bruma"]["credential_sha256"] = sha256(credential.ciphertext).hexdigest()
        self.respond = self.sample_response
        self.assertTrue(resume_search(run.pk))
        with self.approved():
            tasks.run_search_page(**self.delivery(run).args)
        self.assert_run(run, SearchRunStatus.COMPLETED, "", 2)
        self.assertEqual(self.observed_charges, [("bruma.txt", 1, 1), ("bruma.txt", 2, 2)])

    def test_pause_allows_in_flight_page_to_commit_and_blocks_next_scheduled_attempt(self):
        self.account.monthly_limit = 3
        self.account.save(update_fields=["monthly_limit"])
        run = self.make_run("bruma")
        manual = self.make_run("orla", origin=SearchRunOrigin.MANUAL, active=False)

        def pause_in_flight(request):
            Company.objects.filter(pk=run.company_source.company_id).update(monitor_active=False)
            return self.sample_response(request, total=2)

        with self.approved():
            self.respond = pause_in_flight
            tasks.run_search_page(**self.delivery(run).args)
            self.assertEqual(run.queries.get().position, 1)
            self.assertEqual(run.queries.get().pages_processed, 1)
            self.respond = self.sample_response
            tasks.run_search_page(**self.delivery(run).args)
            self.assert_run(run, SearchRunStatus.WAITING_RETRY, "monitor_paused", 1)
            self.assertEqual(run.queries.get().position, 1)
            self.assertEqual(len(self.observed_charges), 1)
            resume_delivery = self.delivery(run)
            tasks.run_search_page(**self.delivery(manual).args)
            self.assert_run(manual, SearchRunStatus.COMPLETED, "", 1)
            Company.objects.filter(pk=run.company_source.company_id).update(monitor_active=True)
            self.clock.return_value = resume_delivery.scheduled_at
            self.respond = lambda request: self.sample_response(request, total=2)
            tasks.run_search_page(**resume_delivery.args)
        self.assert_run(run, SearchRunStatus.COMPLETED, "", 2)
        self.assertEqual(run.queries.get().pages_processed, 2)
        self.assertEqual(self.observed_charges, [
            ("bruma.txt", 1, 1), ("orla.txt", 2, 1), ("bruma.txt", 3, 2),
        ])

    def test_503_and_429_spend_only_the_reserved_attempt_and_respect_retry_after(self):
        self.account.monthly_limit = 3
        self.account.save(update_fields=["monthly_limit"])
        run = self.make_run("bruma")
        with self.approved():
            self.respond = lambda request: httpx.Response(503)
            tasks.run_search_page(**self.delivery(run).args)
            self.assert_run(run, SearchRunStatus.WAITING_RETRY, "transient_error", 1)
            second = self.delivery(run)
            self.assertEqual(second.scheduled_at, self.now + timedelta(seconds=30))
            self.clock.return_value = second.scheduled_at
            self.respond = lambda request: httpx.Response(429, headers={"Retry-After": "120"})
            tasks.run_search_page(**second.args)
            self.assert_run(run, SearchRunStatus.WAITING_RETRY, "rate_limited", 2)
            third = self.delivery(run)
            self.assertEqual(third.scheduled_at, second.scheduled_at + timedelta(seconds=120))
            self.clock.return_value = third.scheduled_at - timedelta(seconds=1)
            tasks.run_search_page(**third.args)
            self.assertEqual(len(self.observed_charges), 2)
            self.clock.return_value = third.scheduled_at
            self.respond = self.sample_response
            tasks.run_search_page(**third.args)
        self.assert_run(run, SearchRunStatus.COMPLETED, "", 3)
        self.assertEqual(self.observed_charges, [
            ("bruma.txt", 1, 1), ("bruma.txt", 2, 2), ("bruma.txt", 3, 3),
        ])

    def test_company_pause_postpones_a_retry_without_resetting_its_failure_count(self):
        run = self.make_run("bruma")
        with self.approved():
            self.respond = lambda request: httpx.Response(503)
            tasks.run_search_page(**self.delivery(run).args)
            retry = self.delivery(run)
            Company.objects.filter(pk=run.company_source.company_id).update(monitor_active=False)
            self.clock.return_value = retry.scheduled_at
            tasks.run_search_page(**retry.args)
            self.assert_run(run, SearchRunStatus.WAITING_RETRY, "monitor_paused", 1)
            self.assertEqual(run.queries.get().retry_count, 1)
            self.assertEqual(len(self.observed_charges), 1)

            Company.objects.filter(pk=run.company_source.company_id).update(monitor_active=True)
            postponed = self.delivery(run)
            self.clock.return_value = postponed.scheduled_at
            self.respond = self.sample_response
            tasks.run_search_page(**postponed.args)
        self.assert_run(run, SearchRunStatus.COMPLETED, "", 2)

    def test_per_run_cap_still_applies_with_monthly_balance_remaining(self):
        run = self.make_run("bruma", max_requests=1)
        with self.approved():
            self.respond = lambda request: httpx.Response(503)
            tasks.run_search_page(**self.delivery(run).args)
            retry = self.delivery(run)
            self.clock.return_value = retry.scheduled_at
            tasks.run_search_page(**retry.args)
        self.assert_run(run, SearchRunStatus.PAUSED, "quota_exhausted", 1)
        self.assertEqual(self.account.usage.get().request_count, 1)
        self.assertEqual(len(self.observed_charges), 1)
