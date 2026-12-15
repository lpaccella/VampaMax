from django.core.management.base import BaseCommand, CommandError

from companies.models import Company
from jobs.services import enqueue_local_job


class Command(BaseCommand):
    help = "Create and enqueue a local test job for an existing company."

    def add_arguments(self, parser):
        parser.add_argument("--company-id", type=int, required=True)

    def handle(self, *args, **options):
        company_id = options["company_id"]
        try:
            job = enqueue_local_job(company_id=company_id)
        except Company.DoesNotExist:
            raise CommandError(f"Company {company_id} does not exist.") from None
        self.stdout.write(str(job.pk))
