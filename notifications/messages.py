"""Render short-lived plain text from frozen notification events."""

from dataclasses import InitVar, dataclass, field
from datetime import date
from itertools import groupby
from operator import itemgetter

from django.views.decorators.debug import sensitive_variables

from analysis.schema import CONFIDENCES, PRIORITIES

from .links import assessment_link, directory_link, inbox_link, internal_id
from .models import EventKind, NotificationEvent


MAX_MESSAGE_LENGTH = 1024


@dataclass(frozen=True, slots=True)
class NotificationMessage:
    """Keep only the event ID in logs and queues. The sender supplies the chat."""

    event: InitVar[NotificationEvent]
    text: str = field(init=False, repr=False)

    @sensitive_variables()
    def __post_init__(self, event):
        # Accept only events, never a caller-provided message or destination.
        if not isinstance(event, NotificationEvent):
            raise ValueError("A notification event is required.")
        text = _render_event(event)
        if not text or len(text) > MAX_MESSAGE_LENGTH:
            raise ValueError("Invalid notification length.")
        object.__setattr__(self, "text", text)

    def send_parameters(self):
        return {"text": self.text, "link_preview_options": {"is_disabled": True}}


def _rating(priority, confidence):
    if (type(priority) is not str or priority not in PRIORITIES
            or type(confidence) is not str or confidence not in CONFIDENCES):
        raise ValueError("Invalid assessment rating.")
    return f"{priority.capitalize()} priority · {confidence.capitalize()} confidence"


@sensitive_variables()
def _alert_text(item):
    link = assessment_link(
        company_id=item.company_id, resource_id=item.resource_id, assessment_id=item.assessment_id,
    )
    result = item.assessment.result
    if not isinstance(result, dict):
        raise ValueError("Invalid assessment rating.")
    rating = _rating(result.get("priority"), result.get("confidence"))
    return (
        f"VampaMax · Possible exposure\n{rating}\n"
        f"Company #{item.company_id} · Resource #{item.resource_id} · Assessment #{item.assessment_id}\n"
        f"Review this assessment\n{link}"
    )


def _totals(count, alerted):
    changes = "change" if count == 1 else "changes"
    return f"{count} {changes}" + (f" · {alerted} already alerted" if alerted else "")


@sensitive_variables()
def _company_changes(rows):
    """Keep enough lines to detect overflow, then count the rest without buffering."""
    count = alerted = size = 0
    lines = []
    for _, resource_id, assessment_id, priority, confidence, already_alerted in rows:
        count += 1
        alerted += already_alerted
        rating = _rating(priority, confidence)
        if size <= MAX_MESSAGE_LENGTH:
            line = (
                f"\nResource #{internal_id(resource_id)} · Assessment #{internal_id(assessment_id)}"
                f" · {rating} · {'Already alerted' if already_alerted else 'New'}"
            )
            size += len(line)
            lines.append((PRIORITIES.index(priority), line))
    lines.sort(key=itemgetter(0), reverse=True)
    return count, alerted, "".join(line for _, line in lines)


@sensitive_variables()
def _summary_text(event):
    # Only the receipt flag frozen at cutoff is authoritative, even on a retry.
    if type(event.local_date) is not date:
        raise ValueError("A local summary date is required.")
    rows = event.members.order_by("item__company_id", "position").values_list(
        "item__company_id", "item__resource_id", "item__assessment_id",
        "item__assessment__result__priority", "item__assessment__result__confidence", "already_alerted",
    ).iterator()
    heading = f"VampaMax · Daily summary · {event.local_date.isoformat()}"
    detailed = compact = heading
    total = confirmed = companies = 0
    for company_id, group in groupby(rows, key=itemgetter(0)):
        companies += 1
        count, alerted, changes = _company_changes(group)
        total += count
        confirmed += alerted
        if len(compact) > MAX_MESSAGE_LENGTH:
            continue
        link = inbox_link(company_id)
        section = f"\n\nCompany #{company_id} · {_totals(count, alerted)}"
        compact += f"{section}\n{link}"
        if len(detailed) <= MAX_MESSAGE_LENGTH:
            detailed += f"{section}{changes}\n{link}"

    if not total:
        raise ValueError("A daily summary requires at least one change.")
    if len(detailed) <= MAX_MESSAGE_LENGTH:
        return detailed
    if len(compact) <= MAX_MESSAGE_LENGTH:
        return compact
    return f"{heading}\n{companies} companies · {_totals(total, confirmed)}\nOpen companies\n{directory_link()}"


@sensitive_variables()
def _render_event(event):
    """Use the recorded event kind and exact targets, without reevaluating policy."""
    if event.kind == EventKind.ALERT:
        return _alert_text(event.item)
    if event.kind == EventKind.SUMMARY:
        return _summary_text(event)
    if event.kind == EventKind.BUDGET:
        return (
            "VampaMax · Analysis budget exhausted\n"
            "Analysis is waiting for funds. Monitoring continues.\n"
            f"Choose a company to review the global budget\n{directory_link()}"
        )
    raise ValueError("Unknown notification type.")
