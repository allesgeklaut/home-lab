"""When does a cron job run next? See SPEC.md."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

BOUNDS = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 7)]
LONGEST = {1: 31, 2: 29, 3: 31, 4: 30, 5: 31, 6: 30,
           7: 31, 8: 31, 9: 30, 10: 31, 11: 30, 12: 31}


def number(text, low, high):
    if not (text.isascii() and text.isdigit()) or not low <= int(text) <= high:
        raise ValueError(f"bad value {text!r}")
    return int(text)


def field(text, low, high):
    values = set()
    for part in text.split(","):
        base, slash, step_text = part.partition("/")
        step = 1
        if slash:
            step = number(step_text, 1, 10000)
            if base != "*" and "-" not in base:
                raise ValueError("a step needs a range")
        if base == "*":
            start, end = low, high
        elif "-" in base:
            first, last = base.split("-", 1)
            start, end = number(first, low, high), number(last, low, high)
            if start > end:
                raise ValueError("range runs backwards")
        else:
            start = end = number(base, low, high)
        values.update(range(start, end + 1, step))
    return sorted(values)


def instants(local, zone, recurring):
    """The UTC instants at which a job due at this naive local time runs."""
    found = []
    for fold in (0, 1):
        utc = local.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc)
        if utc.astimezone(zone).replace(tzinfo=None) == local and utc not in found:
            found.append(utc)
    if found:
        return sorted(found) if recurring else [min(found)]
    if recurring:
        return []
    # Skipped: find the moment the clocks jump.
    low = local.replace(tzinfo=zone, fold=1).astimezone(timezone.utc)
    high = local.replace(tzinfo=zone, fold=0).astimezone(timezone.utc)
    before = low.astimezone(zone).utcoffset()
    while high - low > timedelta(seconds=1):
        middle = low + timedelta(seconds=int((high - low).total_seconds()) // 2)
        if middle.astimezone(zone).utcoffset() == before:
            low = middle
        else:
            high = middle
    return [high]


def next_runs(expr, tz, after, count):
    parts = expr.split()
    if len(parts) != 5:
        raise ValueError("need five fields")
    minutes, hours, days, months, weekdays = (
        field(text, *bounds) for text, bounds in zip(parts, BOUNDS)
    )
    weekdays = {day % 7 for day in weekdays}
    either = not parts[2].startswith("*") and not parts[4].startswith("*")
    if not either and not any(days[0] <= LONGEST[month] for month in months):
        raise ValueError("never matches")
    zone = ZoneInfo(tz)
    recurring = parts[1].startswith("*")
    day = after.astimezone(zone).date() - timedelta(days=2)
    found = set()
    extra = 2
    while extra:
        if len(found) >= count:
            extra -= 1
        if day.month in months:
            by_date = day.day in days
            by_week = day.isoweekday() % 7 in weekdays
            if (by_date or by_week) if either else (by_date and by_week):
                for hour in hours:
                    for minute in minutes:
                        local = datetime(day.year, day.month, day.day, hour, minute)
                        found.update(
                            u for u in instants(local, zone, recurring) if u > after
                        )
        day += timedelta(days=1)
    return sorted(found)[:count]
