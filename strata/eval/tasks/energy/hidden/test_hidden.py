import json
from pathlib import Path

import pytest

DAILY = {'2026-10-23': {'server': 8.913, 'desktop': 17.346, 'heatpump': 43.524}, '2026-10-24': {'server': 10.141, 'desktop': 15.611, 'heatpump': 43.45}, '2026-10-25': {'server': 9.108, 'desktop': 14.996, 'heatpump': 41.099}, '2026-10-26': {'server': 10.059, 'desktop': 14.072, 'heatpump': 42.79}, '2026-10-27': {'server': 10.854, 'desktop': 17.319, 'heatpump': 41.718}}
COST = 86.25


def load():
    return json.loads(Path("report.json").read_text())


def near(value):
    return pytest.approx(value, abs=0.0015)


def test_days():
    assert sorted(load()["daily"]) == sorted(DAILY)


@pytest.mark.parametrize("day", sorted(DAILY))
def test_day(day):
    assert load()["daily"][day] == {k: near(v) for k, v in DAILY[day].items()}


def test_cost():
    assert load()["cost_eur"] == pytest.approx(COST, abs=0.02)
