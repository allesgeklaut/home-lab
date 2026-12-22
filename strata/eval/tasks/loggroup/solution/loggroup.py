import re
from datetime import datetime, timezone

HEAD = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?(Z|[+-]\d\d:\d\d) (DEBUG|INFO|WARN|ERROR|FATAL) (.*)")
UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def summarise(lines):
    records = []
    for line in lines:
        line = line.rstrip("\r\n")
        match = HEAD.fullmatch(line)
        if match:
            stamp, zone, level, message = match.groups()
            when = datetime.fromisoformat(stamp + ("+00:00" if zone == "Z" else zone))
            records.append((when.astimezone(timezone.utc), level, message, []))
        elif records and line:
            records[-1][3].append(line)
    levels, hours, groups = {}, {}, {}
    for when, level, message, trace in records:
        levels[level] = levels.get(level, 0) + 1
        if level not in ("ERROR", "FATAL"):
            continue
        hour = when.strftime("%Y-%m-%dT%H")
        hours[hour] = hours.get(hour, 0) + 1
        key = UUID.sub("<id>", message)
        key = re.sub(r"0x[0-9a-fA-F]+", "<hex>", key)
        key = re.sub(r"\d+", "<n>", key)
        groups.setdefault(key, []).append((when, trace))
    errors = []
    for key, items in groups.items():
        first = min(items, key=lambda item: item[0])
        errors.append({
            "message": key, "count": len(items),
            "first": first[0].strftime("%Y-%m-%dT%H:%M:%SZ"),
            "last": max(t for t, _ in items).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "trace": first[1],
        })
    errors.sort(key=lambda e: (-e["count"], e["first"], e["message"]))
    return {"levels": levels, "hours": dict(sorted(hours.items())), "errors": errors}
