import psycopg
from django.db import connection, transaction
from django.test import TransactionTestCase
from procrastinate.contrib.django.models import ProcrastinateJob
from procrastinate.exceptions import ConnectorException

from companies.models import Company

from .models import Job
from .services import enqueue_local_job
from .tasks import record_local_result


class EnqueueTests(TransactionTestCase):
    def setUp(self):
        self.company = Company.objects.create(name="Estela Nácar")
        self.observer = psycopg.connect(
            **connection.get_connection_params(), autocommit=True
        )
        self.addCleanup(self.observer.close)

    def observed_rows(self):
        with self.observer.cursor() as cursor:
            cursor.execute("SELECT id, company_id FROM jobs_job ORDER BY id")
            jobs = cursor.fetchall()
            cursor.execute(
                "SELECT id, task_name, args->>'job_id', status "
                "FROM procrastinate_jobs ORDER BY id"
            )
            queued_jobs = cursor.fetchall()
        return jobs, queued_jobs

    def get_pending_queue_job(self, job):
        self.assertEqual(Job.objects.get(pk=job.pk).company_id, self.company.pk)
        queued_job = ProcrastinateJob.objects.get(
            task_name=record_local_result.name, args={"job_id": job.pk}
        )
        self.assertEqual(queued_job.status, "todo")
        return queued_job

    def delete_queue_job(self, queue_id):
        # Django's test flush skips the unmanaged Procrastinate model.
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM procrastinate_jobs WHERE id = %s", [queue_id])

    def test_both_rows_become_visible_only_after_commit(self):
        before = self.observed_rows()
        with transaction.atomic():
            job = enqueue_local_job(company_id=self.company.pk)
            queued_job = self.get_pending_queue_job(job)
            self.addCleanup(self.delete_queue_job, queued_job.pk)
            self.assertEqual(self.observed_rows(), before)

        self.assertEqual(
            self.observed_rows(),
            (
                before[0] + [(job.pk, self.company.pk)],
                before[1] + [(queued_job.pk, record_local_result.name, str(job.pk), "todo")],
            ),
        )

    def test_error_after_enqueue_rolls_back_both_rows(self):
        before = self.observed_rows()
        with self.assertRaisesRegex(RuntimeError, "Forced error after enqueue"):
            with transaction.atomic():
                job = enqueue_local_job(company_id=self.company.pk)
                self.get_pending_queue_job(job)
                raise RuntimeError("Forced error after enqueue")

        self.assertEqual(self.observed_rows(), before)

    def test_postgresql_rejecting_enqueue_rolls_back_the_application_job(self):
        before = self.observed_rows()
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(
                    "ALTER TABLE procrastinate_jobs "
                    "ADD CONSTRAINT test_reject_enqueue CHECK (false) NOT VALID"
                )

            with self.assertRaises(ConnectorException) as raised:
                enqueue_local_job(company_id=self.company.pk)

            cause = raised.exception.__cause__
            self.assertIsInstance(cause, psycopg.errors.CheckViolation)
            self.assertEqual(cause.diag.constraint_name, "test_reject_enqueue")
            self.assertFalse(Job.objects.filter(company=self.company).exists())
            # Roll back the temporary constraint before querying from the observer.
            transaction.set_rollback(True)

        self.assertEqual(self.observed_rows(), before)
