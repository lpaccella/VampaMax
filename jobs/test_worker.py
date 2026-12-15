from django.core.management import call_command
from django.test import TransactionTestCase
from procrastinate.contrib.django.models import ProcrastinateJob

from companies.models import Company

from .models import Job
from .tasks import record_local_result


class WorkerTests(TransactionTestCase):
    def test_worker_persists_result_for_the_queued_company_job(self):
        company = Company.objects.create(name="Bruma Nácar")
        job = Job.objects.create(company=company)
        other_job = Job.objects.create(company=Company.objects.create(name="Orla Junco"))

        queue_id = record_local_result.defer(job_id=job.pk)
        self.assertEqual(ProcrastinateJob.objects.get(pk=queue_id).status, "todo")
        self.assertEqual(job.result, "")

        call_command("procrastinate", "worker", "--one-shot")

        self.assertEqual(ProcrastinateJob.objects.get(pk=queue_id).status, "succeeded")
        job.refresh_from_db()
        self.assertEqual(job.company_id, company.pk)
        self.assertEqual(job.result, "Local task completed.")
        other_job.refresh_from_db()
        self.assertEqual(other_job.result, "")
