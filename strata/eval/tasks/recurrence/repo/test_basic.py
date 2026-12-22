from datetime import date

from recurrence import expand


def test_daily():
    d = date(2027, 1, 1)
    assert expand({"freq": "daily", "count": 2}, d, d, date(2027, 2, 1)) == [d, date(2027, 1, 2)]
