from datetime import datetime, timezone
import unittest

from gha_schedule_audit.cron import CronError, CronSchedule


UTC = timezone.utc


class CronTests(unittest.TestCase):
    def test_named_ranges_and_steps_from_a_fixed_value(self):
        schedule = CronSchedule.parse("20/15 6 * jan-mar mon-fri")
        self.assertEqual(
            schedule.slots(datetime(2026, 1, 1, 6, tzinfo=UTC), datetime(2026, 1, 1, 7, tzinfo=UTC)),
            [datetime(2026, 1, 1, 6, minute, tzinfo=UTC) for minute in (20, 35, 50)],
        )

    def test_leap_day_and_century_boundary(self):
        schedule = CronSchedule.parse("0 0 29 FEB *")
        self.assertEqual(schedule.slots(datetime(2100, 2, 1, tzinfo=UTC),
                                        datetime(2100, 3, 1, tzinfo=UTC)), [])
        self.assertEqual(schedule.slots(datetime(2400, 2, 1, tzinfo=UTC),
                                        datetime(2400, 3, 1, tzinfo=UTC)),
                         [datetime(2400, 2, 29, tzinfo=UTC)])

    def test_two_restricted_day_fields_match_either(self):
        schedule = CronSchedule.parse("0 0 2 JAN FRI")
        slots = schedule.slots(datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 10, tzinfo=UTC))
        self.assertEqual([slot.day for slot in slots], [2, 9])
        schedule = CronSchedule.parse("0 0 3 JAN FRI")
        slots = schedule.slots(datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 5, tzinfo=UTC))
        self.assertEqual([slot.day for slot in slots], [2, 3])

    def test_fractional_slot_bounds_respect_explicit_offsets(self):
        schedule = CronSchedule.parse("0 * * * *")
        start = datetime.fromisoformat("2026-12-04T09:00:00.000001+09:00")
        end = datetime.fromisoformat("2026-12-04T11:00:00+09:00")
        self.assertEqual(schedule.slots(start, end), [datetime(2026, 12, 4, 1, tzinfo=UTC)])

    def test_minimum_interval_across_midnight(self):
        with self.assertRaises(CronError):
            CronSchedule.parse("0,59 0,23 * * *")
        CronSchedule.parse("0,59 0,23 * * MON")
