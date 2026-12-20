from django.test import TransactionTestCase
from procrastinate.contrib.django.models import ProcrastinateJob

from companies.models import Company
from jobs.services import enqueue_local_job
from jobs.testing import clean_created_queue_rows_after_test


class QueueCleanupTests(TransactionTestCase):
    def test_cleanup_removes_only_new_deliveries_and_can_be_repeated(self):
        company = Company.objects.create(name="Fictional Queue Isolation")
        clean_created_queue_rows_after_test(self)
        previous = enqueue_local_job(company_id=company.pk)
        previous_queue = ProcrastinateJob.objects.get(args={"job_id": previous.pk})
        cleanup = clean_created_queue_rows_after_test(self)
        created = enqueue_local_job(company_id=company.pk)
        created_queue = ProcrastinateJob.objects.get(args={"job_id": created.pk})
        cleanup()
        cleanup()
        self.assertTrue(ProcrastinateJob.objects.filter(pk=previous_queue.pk).exists())
        self.assertFalse(ProcrastinateJob.objects.filter(pk=created_queue.pk).exists())
