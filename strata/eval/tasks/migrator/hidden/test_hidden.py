import sqlite3

import pytest

from migrate import MigrationError, migrate, plan, rollback


def write(directory, **files):
    directory.mkdir(exist_ok=True)
    for name, text in files.items():
        (directory / f"{name}.sql").write_text(text)
    return directory


def tables(db):
    connection = sqlite3.connect(db)
    names = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name IN ('a','b','c','d','log')")}
    connection.close()
    return names


def make(name):
    return f"CREATE TABLE {name} (x TEXT);\n-- down\nDROP TABLE {name};\n"


def test_dependency_order(tmp_path):
    d = write(tmp_path / "m", m1="-- depends: m3\n" + make("a"), m2=make("b"), m3=make("c"), m4="-- depends: m1, m2\n" + make("d"))
    assert plan(tmp_path / "db", d) == ["m2", "m3", "m1", "m4"]
    assert migrate(tmp_path / "db", d) == ["m2", "m3", "m1", "m4"]
    assert migrate(tmp_path / "db", d) == []


@pytest.mark.parametrize("second", ["-- depends: nothing\n", "-- depends: z3\n"])
def test_bad_dependencies_apply_nothing(tmp_path, second):
    d = write(tmp_path / "m", a1=make("a"), z2=second + make("b"), z3="-- depends: z2\n" + make("c"))
    with pytest.raises(MigrationError):
        migrate(tmp_path / "db", d)
    assert tables(tmp_path / "db") == set()


def test_failure_is_atomic(tmp_path):
    d = write(tmp_path / "m", m1=make("a"), m2="CREATE TABLE b (x);\nINSERT INTO a VALUES ('1');\nINSERT INTO nope VALUES (1);\n", m3=make("c"))
    with pytest.raises(MigrationError):
        migrate(tmp_path / "db", d)
    assert tables(tmp_path / "db") == {"a"}
    connection = sqlite3.connect(tmp_path / "db")
    assert connection.execute("SELECT count(*) FROM a").fetchone() == (0,)
    connection.close()
    assert plan(tmp_path / "db", d) == ["m2", "m3"]


def test_semicolons_and_triggers(tmp_path):
    d = write(tmp_path / "m", m1="""-- first; table
CREATE TABLE a (x TEXT);
CREATE TABLE log (x TEXT);
CREATE TRIGGER t AFTER INSERT ON a BEGIN
  INSERT INTO log VALUES (new.x);
  INSERT INTO log VALUES ('again;');
END;
INSERT INTO a VALUES ('one;two') /* ; */;
""")
    migrate(tmp_path / "db", d)
    connection = sqlite3.connect(tmp_path / "db")
    assert sorted(connection.execute("SELECT x FROM log")) == [("again;",), ("one;two",)]
    connection.close()


def test_changed_file(tmp_path):
    d = write(tmp_path / "m", m1=make("a"))
    migrate(tmp_path / "db", d)
    write(d, m1=make("a") + "-- edited\n", m2=make("b"))
    for call in (plan, migrate):
        with pytest.raises(MigrationError):
            call(tmp_path / "db", d)
    assert tables(tmp_path / "db") == {"a"}


def test_missing_file(tmp_path):
    d = write(tmp_path / "m", m1=make("a"), m2=make("b"))
    migrate(tmp_path / "db", d)
    (d / "m1.sql").unlink()
    with pytest.raises(MigrationError):
        migrate(tmp_path / "db", d)


def test_plan_creates_nothing(tmp_path):
    d = write(tmp_path / "m", m1=make("a"))
    assert plan(tmp_path / "db", d) == ["m1"]
    assert not (tmp_path / "db").exists()


def test_rollback_order(tmp_path):
    d = write(tmp_path / "m", m1="-- depends: m2\n" + make("a"), m2=make("b"), m3=make("c"))
    migrate(tmp_path / "db", d)
    assert rollback(tmp_path / "db", d, 2) == ["m3", "m1"]
    assert tables(tmp_path / "db") == {"b"}
    assert rollback(tmp_path / "db", d, 9) == ["m2"]
    assert migrate(tmp_path / "db", d) == ["m2", "m1", "m3"]


def test_rollback_without_down_changes_nothing(tmp_path):
    d = write(tmp_path / "m", m1="CREATE TABLE a (x);\n", m2=make("b"))
    migrate(tmp_path / "db", d)
    with pytest.raises(MigrationError):
        rollback(tmp_path / "db", d, 2)
    assert tables(tmp_path / "db") == {"a", "b"}


def test_rollback_is_atomic(tmp_path):
    d = write(tmp_path / "m", m1="CREATE TABLE a (x);\n-- down\nDROP TABLE a;\nDROP TABLE nope;\n")
    migrate(tmp_path / "db", d)
    with pytest.raises(MigrationError):
        rollback(tmp_path / "db", d)
    assert tables(tmp_path / "db") == {"a"}
    assert plan(tmp_path / "db", d) == []
