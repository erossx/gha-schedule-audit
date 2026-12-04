"""UTC, five-field GitHub Actions cron expressions, using only the standard library.

Calendar dates are matched before times, so leap days and short months need no
special scheduling shortcuts. These are nominal trigger slots, not a promise
that GitHub starts a workflow at that instant.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, datetime, timezone
import re


class CronError(ValueError):
    """An unsupported cron expression or invalid slot window."""


_MONTH_NAMES = dict(zip(
    "JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split(), range(1, 13)
))
_WEEKDAY_NAMES = dict(zip("SUN MON TUE WED THU FRI SAT".split(), range(7)))


def _number(token: str, minimum: int, maximum: int,
            names: dict[str, int], label: str) -> int:
    if token.upper() in names:
        result = names[token.upper()]
    elif re.fullmatch(r"[0-9]+", token):
        try:
            result = int(token)
        except ValueError as exc:
            raise CronError(f"Invalid number in {label}") from exc
    else:
        raise CronError(f"Invalid {label} value: {token!r}")
    if not minimum <= result <= maximum:
        raise CronError(f"{label} must be between {minimum} and {maximum}: {token!r}")
    return result


def _field(text: str, minimum: int, maximum: int,
           names: dict[str, int], label: str) -> tuple[int, ...]:
    values: set[int] = set()
    for item in text.split(","):
        if not item or item.count("/") > 1:
            raise CronError(f"Invalid {label} list or step: {text!r}")
        base, separator, step_text = item.partition("/")
        step = 1
        if separator:
            if not re.fullmatch(r"[0-9]+", step_text):
                raise CronError(f"{label} step must be a positive integer")
            try:
                step = int(step_text)
            except ValueError as exc:
                raise CronError(f"Invalid {label} step") from exc
            if step == 0:
                raise CronError(f"{label} step must be a positive integer")
        if base == "*":
            first, last = minimum, maximum
        elif "-" in base:
            if base.count("-") != 1:
                raise CronError(f"Invalid {label} range: {base!r}")
            left, right = base.split("-")
            first = _number(left, minimum, maximum, names, label)
            last = _number(right, minimum, maximum, names, label)
            if first > last:
                raise CronError(f"Descending {label} ranges are unsupported: {base!r}")
        else:
            first = _number(base, minimum, maximum, names, label)
            # GitHub documents 20/15 as minutes 20, 35 and 50.
            last = maximum if separator else first
        values.update(range(first, last + 1, step))
    return tuple(sorted(values))


@dataclass(frozen=True)
class CronSchedule:
    """A parsed schedule with an inclusive start and exclusive end slot API.

    Only a bare ``*`` is an unrestricted day field. If both day fields are
    restricted (including steps or explicit full ranges), their matches are
    combined with OR. Otherwise the restricted field controls the date.
    """

    expression: str
    minutes: tuple[int, ...]
    hours: tuple[int, ...]
    days_of_month: tuple[int, ...]
    months: tuple[int, ...]
    days_of_week: tuple[int, ...]
    _dom_unrestricted: bool
    _dow_unrestricted: bool

    @classmethod
    def parse(cls, expression: str) -> CronSchedule:
        """Parse numbers, names, lists, ascending ranges and positive steps.

        Reject schedules with any possible pair of slots less than five
        minutes apart, including across hour/day boundaries outside the
        requested audit window. An impossible calendar combination, such as
        February 31 with an unrestricted weekday, simply has no slots.
        """
        if not isinstance(expression, str) or not expression.isascii():
            raise CronError("Cron must be an ASCII five-field expression")
        if any(ord(character) < 32 and character != "\t" for character in expression):
            raise CronError("Cron must be a single line with spaces or tabs between fields")
        parts = expression.split()
        if len(parts) != 5:
            raise CronError("Cron must have five fields: minute hour day month weekday")
        minute, hour, dom, month, dow = parts
        schedule = cls(
            expression=" ".join(parts),
            minutes=_field(minute, 0, 59, {}, "minute"),
            hours=_field(hour, 0, 23, {}, "hour"),
            days_of_month=_field(dom, 1, 31, {}, "day of month"),
            months=_field(month, 1, 12, _MONTH_NAMES, "month"),
            days_of_week=_field(dow, 0, 6, _WEEKDAY_NAMES, "day of week"),
            _dom_unrestricted=dom == "*",
            _dow_unrestricted=dow == "*",
        )
        schedule._validate_interval()
        return schedule

    def _matches_date(self, day: date) -> bool:
        if day.month not in self.months:
            return False
        dom_matches = day.day in self.days_of_month
        dow_matches = (day.weekday() + 1) % 7 in self.days_of_week
        if self._dom_unrestricted:
            return dow_matches
        if self._dow_unrestricted:
            return dom_matches
        return dom_matches or dow_matches

    def _has_dates(self) -> bool:
        # A restricted weekday always contributes dates in every month.
        if not self._dow_unrestricted or self._dom_unrestricted:
            return True
        # A leap year contains every possible month/day combination.
        return any(day <= calendar.monthrange(2000, month)[1]
                   for month in self.months for day in self.days_of_month)

    def _has_consecutive_dates(self) -> bool:
        # The Gregorian calendar repeats every 400 years. Include the first
        # day of the next cycle to cover a pair across its boundary as well.
        first = date(2000, 1, 1).toordinal()
        last = date(2400, 1, 1).toordinal()
        previous_matches = False
        for ordinal in range(first, last + 1):
            matches = self._matches_date(date.fromordinal(ordinal))
            if previous_matches and matches:
                return True
            previous_matches = matches
        return False

    def _validate_interval(self) -> None:
        if not self._has_dates():
            return
        offsets = [hour * 60 + minute for hour in self.hours for minute in self.minutes]
        too_close = any(right - left < 5 for left, right in zip(offsets, offsets[1:]))
        if not too_close and 1440 + offsets[0] - offsets[-1] < 5:
            too_close = self._has_consecutive_dates()
        if too_close:
            raise CronError("GitHub Actions schedules must be at least 5 minutes apart")

    def slots(self, start: datetime, end: datetime) -> list[datetime]:
        """Return sorted nominal UTC trigger times in ``[start, end)``.

        Bounds must be timezone-aware; any timezone is normalized to UTC.
        Subminute bounds are honored rather than rounded into the window.
        """
        bounds = []
        for label, value in (("start", start), ("end", end)):
            if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
                raise CronError(f"{label} must be a timezone-aware datetime")
            try:
                bounds.append(value.astimezone(timezone.utc))
            except (OverflowError, ValueError) as exc:
                raise CronError(f"{label} cannot be represented in UTC") from exc
        start, end = bounds
        if end < start:
            raise CronError("end must not be before start")
        if end == start:
            return []
        result = []
        for ordinal in range(start.date().toordinal(), end.date().toordinal() + 1):
            day = date.fromordinal(ordinal)
            if not self._matches_date(day):
                continue
            for hour in self.hours:
                for minute in self.minutes:
                    slot = datetime(day.year, day.month, day.day, hour, minute,
                                    tzinfo=timezone.utc)
                    if start <= slot < end:
                        result.append(slot)
        return result
