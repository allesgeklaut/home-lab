import signal
from datetime import datetime, timezone

import pytest

from cron import next_runs


@pytest.fixture(autouse=True)
def bounded():
    """A slow or endless search fails its test instead of stopping the run."""
    def stop(*_):
        raise TimeoutError("too slow")

    signal.signal(signal.SIGALRM, stop)
    signal.alarm(8)
    yield
    signal.alarm(0)


def utc(*parts):
    return datetime(*parts, tzinfo=timezone.utc)


def runs(expr, tz, after, count):
    result = next_runs(expr, tz, after, count)
    assert all(r.utcoffset().total_seconds() == 0 for r in result)
    return [r.strftime("%Y-%m-%d %H:%M") for r in result]


def test_strictly_after():
    assert runs("30 12 * * *", "UTC", utc(2027, 1, 1, 12, 30), 2) == [
        "2027-01-02 12:30", "2027-01-03 12:30"]


def test_lists_ranges_and_steps():
    assert runs("5-20/10,50 8 * * *", "UTC", utc(2027, 1, 1), 4) == [
        "2027-01-01 08:05", "2027-01-01 08:15", "2027-01-01 08:50", "2027-01-02 08:05"]


def test_either_day_field():
    # 13th of the month or Friday.
    assert runs("0 0 13 * 5", "UTC", utc(2027, 1, 1), 4) == [
        "2027-01-08 00:00", "2027-01-13 00:00", "2027-01-15 00:00", "2027-01-22 00:00"]


def test_star_step_day_is_not_restricted():
    # Odd days of the month that are also Mondays.
    assert runs("0 0 */2 * 1", "UTC", utc(2027, 1, 1), 3) == [
        "2027-01-11 00:00", "2027-01-25 00:00", "2027-02-01 00:00"]


def test_sunday_is_0_and_7():
    after = utc(2027, 1, 1)
    assert runs("0 0 * * 7", "UTC", after, 2) == runs("0 0 * * 0", "UTC", after, 2)
    assert runs("0 0 * * 5-7", "UTC", after, 3) == [
        "2027-01-02 00:00", "2027-01-03 00:00", "2027-01-08 00:00"]


def test_local_time():
    assert runs("0 6 * * *", "Europe/Vienna", utc(2027, 1, 1), 1) == ["2027-01-01 05:00"]
    assert runs("0 6 * * *", "Europe/Vienna", utc(2027, 7, 1), 1) == ["2027-07-01 04:00"]


def test_fixed_time_in_the_skipped_hour():
    assert runs("30 2 * * *", "Europe/Vienna", utc(2027, 3, 27, 12), 2) == [
        "2027-03-28 01:00", "2027-03-29 00:30"]


def test_several_skipped_times_run_once():
    assert runs("0,15,45 2 * * *", "Europe/Vienna", utc(2027, 3, 28), 4) == [
        "2027-03-28 01:00", "2027-03-29 00:00", "2027-03-29 00:15", "2027-03-29 00:45"]


def test_skipped_and_real_time_at_the_jump_run_once():
    assert runs("0 2,3 * * *", "Europe/Vienna", utc(2027, 3, 28), 3) == [
        "2027-03-28 01:00", "2027-03-29 00:00", "2027-03-29 01:00"]


def test_recurring_job_skips_the_gap():
    assert runs("30 * * * *", "Europe/Vienna", utc(2027, 3, 28, 0), 3) == [
        "2027-03-28 00:30", "2027-03-28 01:30", "2027-03-28 02:30"]


def test_fixed_time_runs_once_in_the_repeated_hour():
    assert runs("30 2 * * *", "Europe/Vienna", utc(2027, 10, 30, 12), 2) == [
        "2027-10-31 00:30", "2027-11-01 01:30"]


def test_fixed_time_asked_between_the_two_occurrences():
    assert runs("30 2 * * *", "Europe/Vienna", utc(2027, 10, 31, 1, 0), 1) == [
        "2027-11-01 01:30"]


def test_recurring_job_runs_in_both_hours():
    assert runs("0,30 * * * *", "Europe/Vienna", utc(2027, 10, 30, 23, 45), 6) == [
        "2027-10-31 00:00", "2027-10-31 00:30", "2027-10-31 01:00",
        "2027-10-31 01:30", "2027-10-31 02:00", "2027-10-31 02:30"]


def test_half_hour_clock_change():
    # Lord Howe Island moves its clocks by 30 minutes.
    assert runs("15 2 * * *", "Australia/Lord_Howe", utc(2027, 10, 2, 0), 2) == [
        "2027-10-02 15:30", "2027-10-03 15:15"]


def test_after_in_another_zone():
    from zoneinfo import ZoneInfo

    after = datetime(2027, 1, 1, 13, 0, tzinfo=ZoneInfo("Asia/Tokyo"))
    assert runs("0 5 * * *", "UTC", after, 1) == ["2027-01-01 05:00"]


def test_rare_dates_are_fast():
    result = runs("0 0 29 2 *", "Europe/Vienna", utc(2027, 1, 1), 100)
    assert result[0] == "2028-02-28 23:00"
    assert len(result) == 100


@pytest.mark.parametrize("expr", [
    "0 0 30 2 *", "0 0 31 4,6 *", "60 * * * *", "* * 0 * *", "* * * *",
    "*/0 * * * *", "5-1 * * * *", "a * * * *",
])
def test_bad_expressions(expr):
    with pytest.raises(ValueError):
        next_runs(expr, "UTC", utc(2027, 1, 1), 1)
