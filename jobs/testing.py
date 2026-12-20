"""Cleanup for identifier-only jobs created by isolated database tests."""

from django.db import connection
from procrastinate.contrib.django.models import ProcrastinateJob


def clean_created_queue_rows_after_test(test_case):
    """Preserve pre-existing queue rows; Django's flush skips this unmanaged table."""
    baseline = set(ProcrastinateJob.objects.values_list("pk", flat=True))

    def cleanup():
        created = list(set(ProcrastinateJob.objects.values_list("pk", flat=True)) - baseline)
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM procrastinate_jobs WHERE id = ANY(%s)", [created])

    test_case.addCleanup(cleanup)
    return cleanup
