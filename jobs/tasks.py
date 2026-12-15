from django.conf import settings
from procrastinate.contrib.django import app

from .models import Job


LOCAL_RESULT = "Local task completed."


@app.task(name="jobs.record_local_result")
def record_local_result(job_id: int) -> None:
    jobs = Job.objects.using(settings.PROCRASTINATE_DATABASE_ALIAS).filter(pk=job_id)
    if not jobs.filter(result="").update(result=LOCAL_RESULT):
        # A completed job is a no-op. A missing application job still fails.
        jobs.only("pk").get()
