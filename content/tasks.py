"""Deliver a content attempt under its PostgreSQL session lock."""

from contextlib import contextmanager

from asgiref.sync import async_to_sync
from django.conf import settings
from django.db import connections
from procrastinate.contrib.django import app
from procrastinate.exceptions import JobAborted

from .recovery import DELIVERY_TASK_NAME, attempt_lock_key, recover_deliveries as recover_deliveries
from .services import begin_delivery, delivery_jobs, process_delivery


@contextmanager
def _attempt_lock(attempt_id):
    # The lock spans the committed permission use and network I/O without
    # retaining a transaction. PostgreSQL releases it on worker termination.
    connection = connections[settings.PROCRASTINATE_DATABASE_ALIAS]
    key = attempt_lock_key(attempt_id)
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", [key])
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", [key])


@app.task(name=DELIVERY_TASK_NAME, queue="content", retry=2)
def deliver_content(*, attempt_id: int) -> None:
    with _attempt_lock(attempt_id):
        company_id = begin_delivery(attempt_id)
        if company_id is not None:
            cancelled = async_to_sync(process_delivery)(company_id=company_id, attempt_id=attempt_id)
        else:
            cancelled = delivery_jobs(attempt_id).filter(status="doing", abort_requested=True).exists()
        if cancelled:
            raise JobAborted
