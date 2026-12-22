from datetime import datetime
from zoneinfo import ZoneInfo


def revenue_by_day(orders) -> dict[str, int]:
    """{"YYYY-MM-DD": cents} in the shop's time zone."""
    days: dict[str, int] = {}
    for order in orders.orders:
        if order["cancelled"]:
            continue
        day = datetime.fromisoformat(order["created"]).astimezone(ZoneInfo("Europe/Vienna")).date().isoformat()
        days[day] = days.get(day, 0) + order["total"]
    return days
