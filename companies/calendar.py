from calendar import monthrange
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo


INTERVALS = {
    "1h": timedelta(hours=1),
    "6h": timedelta(hours=6),
    "12h": timedelta(hours=12),
    "24h": timedelta(hours=24),
    "48h": timedelta(hours=48),
    "1w": timedelta(weeks=1),
    "15d": timedelta(days=15),
}


def next_due_at(previous_due_at, time_zone, interval, anchor):
    """Return the next UTC instant; anchor is the original local datetime."""
    if previous_due_at.utcoffset() is None or anchor.tzinfo is not None:
        raise ValueError("Expected an aware previous instant and a naive local anchor")
    zone = ZoneInfo(time_zone)
    previous = previous_due_at.astimezone(timezone.utc)
    if interval in INTERVALS:
        return previous + INTERVALS[interval]
    if interval != "1mo":
        raise ValueError("Unknown monitoring interval")
    local = previous.astimezone(zone)
    year = local.year + (local.month == 12)
    month = local.month % 12 + 1
    day = min(anchor.day, monthrange(year, month)[1])
    target = datetime(year, month, day, anchor.hour, anchor.minute, anchor.second, anchor.microsecond)
    # fold=0 selects the first occurrence and shifts a nonexistent time
    # forward by the gap when converted through UTC.
    return target.replace(tzinfo=zone, fold=0).astimezone(timezone.utc)
