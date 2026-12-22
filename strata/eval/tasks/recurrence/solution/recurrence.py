import calendar
from datetime import date, timedelta


def _series(rule, start):
    freq, step = rule["freq"], rule.get("interval", 1)
    if freq == "daily":
        day = start
        while True:
            yield day
            day += timedelta(step)
    elif freq == "weekly":
        days = sorted(set(rule.get("byweekday", [start.weekday()])))
        week = start - timedelta(start.weekday())
        while True:
            for d in days:
                day = week + timedelta(d)
                if day >= start:
                    yield day
            week += timedelta(7 * step)
    else:
        index = start.year * 12 + start.month - 1
        while True:
            y, m = divmod(index, 12)
            yield date(y, m + 1, min(start.day, calendar.monthrange(y, m + 1)[1]))
            index += step


def expand(rule, start, window_start, window_end):
    if rule.get("freq") not in ("daily", "weekly", "monthly"):
        raise ValueError("freq")
    count, until = rule.get("count"), rule.get("until")
    days = rule.get("byweekday")
    if (rule.get("interval", 1) < 1 or (count is not None and count < 0)
            or (count is not None and until is not None)
            or (days is not None and (not days or any(d not in range(7) for d in days)))):
        raise ValueError("rule")
    move = rule.get("move", {})
    exclude = set(rule.get("exclude", []))
    horizon = max([window_end, *move])
    found = set()
    for n, day in enumerate(_series(rule, start)):
        if (count is not None and n >= count) or (until and day > until) or day > horizon:
            break
        if day in exclude:
            continue
        actual = move.get(day, day)
        if window_start <= actual <= window_end:
            found.add(actual)
    return sorted(found)
