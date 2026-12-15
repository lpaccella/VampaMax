from datetime import datetime, timedelta, timezone

from django.test import SimpleTestCase

from .calendar import next_due_at


UTC = timezone.utc


class CalendarTests(SimpleTestCase):
    def test_fixed_intervals(self):
        previous = datetime(2027, 1, 31, 9, tzinfo=UTC)
        for interval, hours in (("1h", 1), ("6h", 6), ("12h", 12), ("24h", 24),
                                ("48h", 48), ("1w", 168), ("15d", 360)):
            with self.subTest(interval=interval):
                self.assertEqual(next_due_at(previous, "UTC", interval, datetime(2027, 1, 31, 9)),
                                 previous + timedelta(hours=hours))

    def test_monthly_boundaries(self):
        cases = [
            (datetime(2027, 1, 31, 9, tzinfo=UTC), datetime(2027, 2, 28, 9, tzinfo=UTC)),
            (datetime(2027, 2, 28, 9, tzinfo=UTC), datetime(2027, 3, 31, 9, tzinfo=UTC)),
            (datetime(2028, 1, 31, 9, tzinfo=UTC), datetime(2028, 2, 29, 9, tzinfo=UTC)),
            (datetime(2027, 12, 31, 9, tzinfo=UTC), datetime(2028, 1, 31, 9, tzinfo=UTC)),
        ]
        for previous, expected in cases:
            with self.subTest(previous=previous):
                self.assertEqual(next_due_at(previous, "UTC", "1mo", datetime(2027, 1, 31, 9)), expected)

    def test_daylight_transitions_restore_anchor_time(self):
        cases = [
            (datetime(2027, 2, 28, 1, 30, tzinfo=UTC), datetime(2027, 3, 28, 1, 30, tzinfo=UTC), 28),
            (datetime(2027, 3, 28, 1, 30, tzinfo=UTC), datetime(2027, 4, 28, 0, 30, tzinfo=UTC), 28),
            (datetime(2027, 9, 30, 0, 30, tzinfo=UTC), datetime(2027, 10, 31, 0, 30, tzinfo=UTC), 31),
            (datetime(2027, 10, 31, 0, 30, tzinfo=UTC), datetime(2027, 11, 30, 1, 30, tzinfo=UTC), 31),
        ]
        for previous, expected, day in cases:
            with self.subTest(previous=previous):
                self.assertEqual(next_due_at(previous, "Europe/Paris", "1mo", datetime(2027, 1, day, 2, 30)), expected)
