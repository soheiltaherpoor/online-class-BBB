"""Pure scheduling helpers: expand a room's recurrence rule into concrete (timezone-aware) start times."""
from datetime import datetime, timedelta

from dateutil.rrule import DAILY, MONTHLY, WEEKLY, rrule


def build_rule(room):
    dtstart = datetime.combine(room.start_date, room.start_time).replace(second=0, microsecond=0)
    interval = max(1, room.interval or 1)
    if room.frequency == "daily":
        return rrule(DAILY, dtstart=dtstart, interval=interval)
    if room.frequency == "monthly":
        return rrule(MONTHLY, dtstart=dtstart, interval=interval, bymonthday=dtstart.day)
    days = room.weekday_list or [dtstart.weekday()]
    return rrule(WEEKLY, dtstart=dtstart, interval=interval, byweekday=days)


def _localize(naive: datetime, tz) -> datetime:
    return naive.replace(tzinfo=tz)


def occurrence_starts(room, tz, after: datetime, before: datetime) -> list[datetime]:
    """All scheduled starts in [after, before] as aware datetimes (rules are evaluated in local wall-clock time)."""
    rule = build_rule(room)
    lo = after.astimezone(tz).replace(tzinfo=None)
    hi = before.astimezone(tz).replace(tzinfo=None)
    return [_localize(d, tz) for d in rule.between(lo, hi, inc=True)]


def next_occurrences(room, tz, after: datetime, count: int) -> list[datetime]:
    rule = build_rule(room)
    lo = after.astimezone(tz).replace(tzinfo=None)
    result = []
    for d in rule.xafter(lo, count=count, inc=True):
        result.append(_localize(d, tz))
    return result


def window(start: datetime, duration_minutes: int, before_min: int, after_min: int) -> tuple[datetime, datetime]:
    """Access window for one session: [start - before, start + duration + after]."""
    return start - timedelta(minutes=before_min), start + timedelta(minutes=duration_minutes + after_min)
