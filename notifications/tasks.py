"""Periodic notification dispatch and one explicitly authorized delivery."""

import httpx
from django.conf import settings
from django.utils import timezone
from procrastinate.contrib.django import app

from .delivery import deliver_event
from .dispatch import dispatch_notifications, sender_enabled
from .recovery import recover_deliveries


class _TelegramTransport(httpx.BaseTransport):
    """Open the network transport only after the sender validates and claims the event."""

    def __init__(self):
        self._transport = None

    def handle_request(self, request):
        self._transport = httpx.HTTPTransport(retries=0, trust_env=False)
        return self._transport.handle_request(request)

    def close(self):
        if self._transport is not None:
            self._transport.close()


@app.task(name="notifications.deliver_notification", queue="notifications", retry=0)
def deliver_notification(*, event_id: int) -> None:
    if sender_enabled():
        deliver_event(event_id=event_id, transport=_TelegramTransport())


# The periodic deferrer includes the latest tick at worker startup. Use the
# actual execution time for cutoffs even when the queued timestamp is old.
@app.periodic(cron=f"* * * * * */{settings.JOB_RECOVERY_INTERVAL_SECONDS}")
@app.task(
    name="notifications.notification_tick", queue="maintenance",
    queueing_lock="notifications.notification_tick", retry=0,
)
def notification_tick(timestamp: int) -> None:
    recover_deliveries()
    dispatch_notifications(clock=timezone.now)
