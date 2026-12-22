from datetime import date as D

import pytest
from recurrence import expand

FAR = D(2030, 1, 1)


def run(rule, start, a=None, b=FAR):
    return expand(rule, start, a or start, b)


def test_monthly_clamps_and_returns():
    assert run({"freq": "monthly", "count": 4}, D(2027, 1, 31)) == [
        D(2027, 1, 31), D(2027, 2, 28), D(2027, 3, 31), D(2027, 4, 30)]


def test_monthly_interval_leap():
    assert run({"freq": "monthly", "interval": 12, "count": 2}, D(2028, 2, 29)) == [
        D(2028, 2, 29), D(2029, 2, 28)]


def test_weekly_skips_days_before_start():
    assert run({"freq": "weekly", "byweekday": [4, 0], "count": 3}, D(2027, 1, 6)) == [
        D(2027, 1, 8), D(2027, 1, 11), D(2027, 1, 15)]


def test_weekly_interval_counts_weeks_from_start_week():
    assert run({"freq": "weekly", "interval": 2, "byweekday": [6, 0], "count": 3}, D(2027, 1, 10)) == [
        D(2027, 1, 10), D(2027, 1, 18), D(2027, 1, 24)]


def test_count_includes_outside_window_and_excluded():
    rule = {"freq": "daily", "count": 5, "exclude": [D(2027, 1, 4)]}
    assert run(rule, D(2027, 1, 1), D(2027, 1, 3)) == [D(2027, 1, 3), D(2027, 1, 5)]


def test_until_included():
    assert run({"freq": "daily", "interval": 3, "until": D(2027, 1, 7)}, D(2027, 1, 1)) == [
        D(2027, 1, 1), D(2027, 1, 4), D(2027, 1, 7)]


def test_move_into_window_from_outside():
    rule = {"freq": "daily", "move": {D(2027, 3, 1): D(2027, 1, 2)}}
    assert run(rule, D(2027, 1, 1), b=D(2027, 1, 3)) == [D(2027, 1, 1), D(2027, 1, 2), D(2027, 1, 3)]


def test_move_out_ignored_key_and_exclude():
    rule = {"freq": "daily", "count": 3, "exclude": [D(2027, 1, 3)],
            "move": {D(2027, 1, 1): D(2027, 2, 1), D(2027, 1, 3): D(2027, 1, 9),
                     D(2027, 1, 8): D(2027, 1, 2)}}
    assert run(rule, D(2027, 1, 1), b=D(2027, 1, 31)) == [D(2027, 1, 2)]


def test_window_before_start_and_zero_count():
    assert expand({"freq": "daily"}, D(2027, 5, 1), D(2027, 1, 1), D(2027, 2, 1)) == []
    assert run({"freq": "daily", "count": 0}, D(2027, 1, 1)) == []


@pytest.mark.parametrize("rule", [
    {"freq": "yearly"}, {"freq": "daily", "interval": 0}, {"freq": "daily", "count": -1},
    {"freq": "daily", "count": 1, "until": D(2027, 2, 1)}, {"freq": "weekly", "byweekday": [7]},
    {"freq": "weekly", "byweekday": []},
])
def test_invalid(rule):
    with pytest.raises(ValueError):
        run(rule, D(2027, 1, 1))
