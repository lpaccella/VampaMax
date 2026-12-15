from django.conf import settings
from django.db import transaction

from companies.models import Company

from .models import Job
from .tasks import record_local_result


def enqueue_local_job(*, company_id: int) -> Job:
    using = settings.PROCRASTINATE_DATABASE_ALIAS
    with transaction.atomic(using=using):
        company = Company.objects.using(using).get(pk=company_id)
        job = Job.objects.using(using).create(company=company)
        # The synchronous Django connector uses the same database transaction.
        record_local_result.defer(job_id=job.pk)
    return job
