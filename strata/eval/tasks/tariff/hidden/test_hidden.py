import random

import pytest

from fees import fee

from datetime import date, datetime, timedelta

HOLIDAYS = {date.fromisoformat(d) for d in (
    "2026-01-01", "2026-01-06", "2026-04-06", "2026-05-01", "2026-05-14",
    "2026-05-25", "2026-06-04", "2026-08-15", "2026-10-26", "2026-11-01",
    "2026-12-08", "2026-12-25", "2026-12-26", "2027-01-01", "2027-01-06")}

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


def expected(stay):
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


def make(start, minutes, vehicle="car", member=False, lost=False):
    return {"vehicle": vehicle, "in": start.isoformat(timespec="minutes"),
            "out": (start + timedelta(minutes=minutes)).isoformat(timespec="minutes"),
            "member": member, "lost": lost}


def when(rng, kind="any", hours=(0, 24)):
    """A start time on a working day, a day off, the day before one, or any day."""
    while True:
        day = date(2026, 1, 1) + timedelta(days=rng.randrange(365))
        if (kind == "any" or (kind == "work" and not off(day)) or (kind == "off" and off(day))
                or (kind == "holiday" and day in HOLIDAYS)
                or (kind == "eve" and off(day + timedelta(days=1)))):
            minute = rng.randrange(hours[0] * 60, hours[1] * 60)
            return datetime(day.year, day.month, day.day) + timedelta(minutes=minute)


def any_vehicle(rng):
    return rng.choice(("car", "van", "moto", "ev"))


GROUPS = {
    "very_short": lambda rng: make(when(rng), rng.choice((1, 14, 15, 16, 17, 29, 30, 31, 36, 37)),
                                   any_vehicle(rng), rng.random() < 0.3),
    "minutes_over": lambda rng: make(when(rng, "work", (8, 14)),
                                     30 * rng.randrange(1, 9) + rng.choice((-1, 0, 1, 5, 6, 7, 8))),
    "working_days": lambda rng: make(when(rng, "work"), rng.randrange(30, 600)),
    "days_off": lambda rng: make(when(rng, "off"), rng.randrange(30, 600)),
    "nights": lambda rng: make(when(rng, "any", (16, 24)), rng.randrange(120, 900)),
    "holidays": lambda rng: make(when(rng, "holiday") - timedelta(hours=rng.randrange(0, 30)),
                                 rng.randrange(60, 900)),
    "electric": lambda rng: make(when(rng, rng.choice(("work", "work", "off")), (9, 16)),
                                 rng.randrange(20, 420), "ev"),
    "other_vehicles": lambda rng: make(when(rng), rng.randrange(20, 1300),
                                       rng.choice(("van", "moto"))),
    "several_days": lambda rng: make(when(rng), rng.randrange(1400, 8000), any_vehicle(rng)),
    "members": lambda rng: make(when(rng, rng.choice(("work", "off", "eve"))),
                                rng.randrange(20, 2000), any_vehicle(rng), True),
    "lost_tickets": lambda rng: make(when(rng), rng.choice((rng.randrange(1, 40), rng.randrange(1, 6000), 1440, 1441)),
                                     any_vehicle(rng), rng.random() < 0.5, True),
}


@pytest.mark.parametrize("batch", range(10))
@pytest.mark.parametrize("group", sorted(GROUPS))
def test_bills(group, batch):
    rng = random.Random(f"{group}-{batch}")
    wrong = []
    for _ in range(5):
        stay = GROUPS[group](rng)
        got = fee(dict(stay))
        if type(got) is not int or got != expected(stay):
            wrong.append((stay, got, expected(stay)))
    assert not wrong, wrong[:3]
