import subprocess
from datetime import date, timedelta
from pathlib import Path

import pytest

SCRIPT = Path("rotate.sh").resolve()


def name(day, time=None):
    return f"backup-{day}{'_' + time if time else ''}.tar.gz"


def order(item):
    return (item[7:17], item[18:22] if item[17] == "_" else "0000")


def run(*args, cwd):
    return subprocess.run(["bash", str(SCRIPT), *map(str, args)], capture_output=True, text=True, timeout=30, cwd=cwd)


def fill(directory, names):
    directory.mkdir(exist_ok=True)
    for item in names:
        (directory / item).write_text("x")
    return directory


def left(directory):
    return sorted(p.name for p in directory.iterdir())


DAYS = [name(date(2026, 1, 1) + timedelta(days=i)) for i in range(100)]


def expected(names, daily, weekly, monthly):
    keep = set()
    for count, key in ((daily, lambda d: d), (weekly, lambda d: d.isocalendar()[:2]), (monthly, lambda d: (d.year, d.month))):
        latest = {}
        for item in sorted(names, key=order):
            latest[key(date.fromisoformat(item[7:17]))] = item
        keep |= {latest[k] for k in sorted(latest)[::-1][:count]}
    return keep


def check(tmp_path, names, args, counts):
    directory = fill(tmp_path / "b", names)
    result = run(*args, directory, cwd=tmp_path)
    keep = expected(names, *counts)
    assert result.returncode == 0, result.stderr
    assert left(directory) == sorted(keep)
    assert result.stdout.splitlines() == [f"delete {n}" for n in sorted(set(names) - keep, key=order)]


def test_defaults(tmp_path):
    check(tmp_path, DAYS, [], (7, 4, 6))


def test_options(tmp_path):
    check(tmp_path, DAYS, ["--daily", "3", "--weekly", "0", "--monthly", "2"], (3, 0, 2))


def test_gaps_and_iso_year(tmp_path):
    names = [name(d) for d in ("2024-12-23", "2024-12-29", "2024-12-30", "2025-01-02", "2025-01-06",
                               "2025-03-31", "2026-12-28", "2027-01-03", "2027-01-04")]
    check(tmp_path, names, ["--daily", "1", "--weekly", "3", "--monthly", "0"], (1, 3, 0))


def test_times_within_a_day(tmp_path):
    names = [name("2026-03-01"), name("2026-03-01", "2359"), name("2026-03-01", "0900"),
             name("2026-02-28", "0100"), name("2026-02-28", "1300")]
    check(tmp_path, names, ["--daily", "2", "--weekly", "0", "--monthly", "0"], (2, 0, 0))


def test_other_files_untouched(tmp_path):
    others = ["notes.txt", "backup-2020-01-01.tar.gz.part", "old-backup-2020-01-01.tar.gz", "backup-latest.tar.gz"]
    directory = fill(tmp_path / "my backups", DAYS[:5] + others)
    (directory / "backup-2019-01-01.tar.gz").mkdir()
    before = set(left(directory))
    result = run(directory, "--daily", "1", "--weekly", "0", "--monthly", "0", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert before - set(left(directory)) == set(DAYS[:4])


def test_dry_run(tmp_path):
    directory = fill(tmp_path / "b", DAYS[:10])
    result = run("--dry-run", directory, cwd=tmp_path)
    assert result.returncode == 0
    assert len(result.stdout.splitlines()) == len(set(DAYS[:10]) - expected(DAYS[:10], 7, 4, 6))
    assert left(directory) == sorted(DAYS[:10])


def test_empty(tmp_path):
    result = run(fill(tmp_path / "b", []), cwd=tmp_path)
    assert result.returncode == 0 and result.stdout == ""


@pytest.mark.parametrize("args", [["--nope"], ["--daily"], ["--daily", "x"], ["--weekly", "-1"], ["EXTRA"], ["NONE"]])
def test_usage_errors(tmp_path, args):
    directory = fill(tmp_path / "b", DAYS[:20])
    if args == ["NONE"]:
        result = run("--daily", "1", cwd=directory)
    elif args == ["EXTRA"]:
        result = run(directory, tmp_path, cwd=tmp_path)
    else:
        result = run(directory, *args, cwd=tmp_path)
    assert result.returncode == 2 and result.stderr
    assert left(directory) == sorted(DAYS[:20])


def test_not_a_directory(tmp_path):
    assert run(tmp_path / "nope", cwd=tmp_path).returncode == 2
