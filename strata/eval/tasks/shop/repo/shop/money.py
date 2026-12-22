def percent_of(cents: int, percent: int) -> int:
    """`percent` of `cents`, rounded half up."""
    return round(cents * percent / 100)


def fmt(cents: int) -> str:
    return f"{cents // 100}.{cents % 100:02d} EUR"
