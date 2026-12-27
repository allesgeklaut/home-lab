from datetime import date, datetime, timedelta
from pathlib import Path

HOLIDAYS = {date.fromisoformat(line) for line in
            (Path(__file__).parent / "holidays.txt").read_text().split()}

R = {
    "free": 15,          # stays up to this many minutes cost nothing
    "forgive": 6,        # a later half hour begun by at most this is not charged
    "day": 130, "day_off": 80, "night": 50, "night_off": 90,
    "ev": 70, "ev_from": 11, "ev_to": 15,
    "cap": {"car": 1900, "ev": 1900, "van": 2600, "moto": 900},
    "minimum": 200,
    "member": 15, "member_off": 5,
    "lost": 1500,
}


def off(day):
    return day.weekday() >= 5 or day in HOLIDAYS


def unit_price(at, vehicle):
    if 7 <= at.hour < 19:
        if off(at.date()):
            return R["day_off"]
        if vehicle == "ev" and R["ev_from"] <= at.hour < R["ev_to"]:
            return R["ev"]
        return R["day"]
    morning = at.date() + timedelta(days=1) if at.hour >= 19 else at.date()
    return R["night_off"] if off(morning) else R["night"]


def fee(stay):
    start = datetime.fromisoformat(stay["in"])
    minutes = int((datetime.fromisoformat(stay["out"]) - start).total_seconds()) // 60
    vehicle = stay["vehicle"]
    cap = R["cap"][vehicle]
    if stay["lost"]:
        return cap * max(1, -(-minutes // 1440)) + R["lost"]
    if minutes <= R["free"]:
        return 0
    units = -(-minutes // 30)
    if units > 1 and minutes - (units - 1) * 30 <= R["forgive"]:
        units -= 1
    total = 0
    for first in range(0, units, 48):
        block = sum(unit_price(start + timedelta(minutes=30 * i), vehicle)
                    for i in range(first, min(first + 48, units)))
        if vehicle == "van":
            block = block * 3 // 2
        elif vehicle == "moto":
            block = block // 2 // 10 * 10
        total += min(block, cap)
    total = max(total, R["minimum"])
    if stay["member"]:
        percent = R["member_off"] if off(start.date()) else R["member"]
        total = total * (100 - percent) // 100 // 5 * 5
    return total
