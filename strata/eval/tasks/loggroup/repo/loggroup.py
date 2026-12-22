import re


def summarise(lines):
    levels, hours, errors = {}, {}, {}
    for line in lines:
        parts = line.strip().split(" ", 2)
        if len(parts) < 3:
            continue
        stamp, level, message = parts
        levels[level] = levels.get(level, 0) + 1
        if level == "ERROR":
            hour = stamp[:13]
            hours[hour] = hours.get(hour, 0) + 1
            key = re.sub(r"\d", "<n>", message)
            group = errors.setdefault(key, {"message": key, "count": 0, "first": stamp, "last": stamp, "trace": []})
            group["count"] += 1
            group["last"] = stamp
    return {"levels": levels, "hours": hours, "errors": list(errors.values())}
