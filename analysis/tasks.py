"""Autodiscovered by Procrastinate's Django tasks-module discovery."""

from procrastinate.contrib.django import app


@app.task(name="analysis.deliver_analysis", queue="analysis", retry=0)
def deliver_analysis(*, attempt_id: int) -> None:
    from .workflow import execute_attempt

    execute_attempt(attempt_id=attempt_id)


from .resume import RESUME_TICK_INTERVAL_SECONDS


@app.periodic(cron=f"* * * * * */{RESUME_TICK_INTERVAL_SECONDS}")
@app.task(name="analysis.resume_tick", queue="maintenance", queueing_lock="analysis.resume_tick")
def resume_tick(timestamp: int) -> None:
    """Use the current UTC clock; a delayed tick never reopens an expired month."""
    from .resume import resume_pending

    resume_pending()


# Import registers its periodic task during Procrastinate task autodiscovery.
from .recovery import recover_deliveries  # noqa: E402,F401
