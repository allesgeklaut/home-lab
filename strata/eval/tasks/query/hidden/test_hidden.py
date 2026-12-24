import random
import re
import sqlite3
import time
from pathlib import Path

import pytest

import query
from query import QueryError, run

TABLES = {
    "emp": (["id", "name", "dept", "boss", "salary", "bonus"], [
        [1, "Ada", 10, None, 120, 10], [2, "bob", 10, 1, 90, None], [3, "Cleo", 20, 1, 90, 0],
        [4, "dan", 20, 3, -7, 3], [5, "Eve", None, 3, 70, None], [6, "o'Neil", 30, 1, None, 5],
        [7, "Ada", 30, 6, 55, -4], [8, None, 10, 2, 0, 0]]),
    "dept": (["id", "title", "floor"], [
        [10, "Ops", 1], [20, "Dev", 2], [30, "dev_ops", None], [40, "Empty", 4]]),
}


def reference(tables, sql):
    db = sqlite3.connect(":memory:")
    for name, (columns, rows) in tables.items():
        db.execute(f"CREATE TABLE {name} ({', '.join(columns)})")
        db.executemany(f"INSERT INTO {name} VALUES ({', '.join('?' * len(columns))})", rows)
    return db.execute(sql).fetchall()


def normal(rows):
    return [tuple(round(v, 6) if isinstance(v, float) else v for v in row) for row in rows]


def check(sql, ordered=False, tables=TABLES):
    uses = r"(import|from|__import__\W+|import_module\W+)\s*_?sqlite"
    assert not re.search(uses, Path(query.__file__).read_text()), "uses sqlite3"
    want, got = normal(reference(tables, sql)), normal(run(tables, sql))
    if not ordered:
        want, got = sorted(want, key=repr), sorted(got, key=repr)
    assert got == want, sql


@pytest.mark.parametrize("sql", [
    "SELECT * FROM emp", "select name, salary + bonus * 2 from emp",
    "SELECT salary / 4, salary % 4, -salary / 4, salary / bonus, salary % bonus FROM emp",
    "SELECT name FROM emp WHERE salary > 60 AND NOT bonus = 0 OR dept IS NULL",
    "SELECT id, bonus > 0, NOT bonus, bonus AND salary, bonus OR NULL FROM emp",
    "SELECT id, dept IN (10, NULL), dept NOT IN (10, NULL), dept NOT IN (10, 20) FROM emp",
    "SELECT id, salary BETWEEN bonus AND 90, salary NOT BETWEEN 0 AND 90 FROM emp",
    "SELECT name FROM emp WHERE name LIKE 'a_a' OR name LIKE '%O%'",
    "SELECT title FROM dept WHERE title LIKE 'dev%' AND title NOT LIKE '%.%'",
    "SELECT name FROM emp WHERE name = 'o''Neil'",
    "SELECT COALESCE(bonus, salary, -1) FROM emp",
    "SELECT 1 + 2 * 3 - -4, 7 / -2, -7 % 2, 1 = 1 = 1, 2 < 3 = 1, NOT 1 = 2",
])
def test_expressions(sql):
    check(sql if " FROM " in sql.upper() else sql + " FROM dept")


@pytest.mark.parametrize("sql", [
    "SELECT e.name, d.title FROM emp e JOIN dept d ON e.dept = d.id",
    "SELECT * FROM emp e LEFT JOIN dept d ON e.dept = d.id",
    "SELECT d.*, e.name FROM dept d LEFT JOIN emp e ON d.id = e.dept AND e.salary > 80",
    "SELECT e.name, b.name FROM emp e LEFT JOIN emp b ON e.boss = b.id",
    "SELECT e.id, d.id FROM emp e INNER JOIN dept d ON e.salary > d.floor * 50",
    "SELECT e.id, d.id FROM emp e LEFT JOIN dept d ON d.floor = e.bonus OR d.id = e.dept",
    "SELECT e.name FROM emp e LEFT JOIN dept d ON e.dept = d.id WHERE d.id IS NULL",
    "SELECT e.name, b.name, d.title FROM emp e JOIN emp b ON b.id = e.boss LEFT JOIN dept d ON d.id = b.dept",
])
def test_joins(sql):
    check(sql)


@pytest.mark.parametrize("sql", [
    "SELECT COUNT(*), COUNT(bonus), COUNT(DISTINCT salary), SUM(bonus), MIN(name), MAX(salary), AVG(salary) FROM emp",
    "SELECT COUNT(*), SUM(salary), MIN(salary), AVG(salary), COUNT(salary) FROM emp WHERE id > 100",
    "SELECT dept, COUNT(*), SUM(salary) FROM emp GROUP BY dept",
    "SELECT dept, bonus IS NULL, COUNT(*) FROM emp GROUP BY dept, bonus IS NULL",
    "SELECT dept, MAX(salary) - MIN(salary) FROM emp GROUP BY dept HAVING COUNT(*) > 1",
    "SELECT dept FROM emp GROUP BY dept HAVING AVG(salary) > 50 OR SUM(bonus) IS NULL",
    "SELECT d.title, COUNT(e.id), SUM(e.salary) FROM dept d LEFT JOIN emp e ON e.dept = d.id GROUP BY d.title",
    "SELECT COALESCE(SUM(bonus), 0) + COUNT(*) FROM emp WHERE name = 'nobody'",
    "SELECT id % 3, COUNT(*) FROM emp WHERE id > 100 GROUP BY id % 3",
])
def test_aggregates(sql):
    check(sql)


@pytest.mark.parametrize("sql", [
    "SELECT id, salary FROM emp ORDER BY salary, id", "SELECT id, salary FROM emp ORDER BY salary DESC, id",
    "SELECT name, id FROM emp ORDER BY name DESC, id DESC",
    "SELECT id, salary + bonus AS total FROM emp ORDER BY total DESC, id",
    "SELECT name FROM emp ORDER BY salary * -1, id LIMIT 3 OFFSET 2",
    "SELECT DISTINCT dept AS d FROM emp ORDER BY d DESC",
    "SELECT DISTINCT salary AS s, bonus IS NULL AS n FROM emp ORDER BY s, n LIMIT 4",
    "SELECT dept, SUM(salary) AS s FROM emp GROUP BY dept ORDER BY s DESC, dept LIMIT 2",
    "SELECT dept FROM emp GROUP BY dept ORDER BY COUNT(*) DESC, dept",
])
def test_ordering(sql):
    check(sql, ordered=True)


@pytest.mark.parametrize("sql", [
    "SELECT", "SELECT * FROM", "SELECT * FROM emp WHERE", "SELECT * FROM nope",
    "SELECT nope FROM emp", "SELECT id FROM emp e JOIN dept d ON e.dept = d.id",
    "SELECT * FROM emp WHERE COUNT(*) > 1", "SELECT * FROM emp extra junk",
    "SELECT emp.id FROM emp e", "SELECT (1 + 2 FROM emp", "SELECT * FROM emp WHERE name = 'x",
])
def test_errors(sql):
    with pytest.raises(QueryError):
        run(TABLES, sql)


def condition(rng, depth):
    if depth and rng.random() < 0.6:
        kind = rng.choice(["AND", "OR", "NOT"])
        if kind == "NOT":
            return f"NOT ({condition(rng, depth - 1)})"
        return f"({condition(rng, depth - 1)}) {kind} {condition(rng, depth - 1)}"
    number = lambda: rng.choice(["a.x", "a.y", "b.x", "b.z", "0", "2", "NULL", "a.x + b.z", "a.y / b.x", "a.x % 3"])
    return rng.choice([
        lambda: f"{number()} {rng.choice(['=', '!=', '<', '<=', '>', '>='])} {number()}",
        lambda: f"{number()} {rng.choice(['IN', 'NOT IN'])} ({number()}, {number()}, 1)",
        lambda: f"{number()} {rng.choice(['BETWEEN', 'NOT BETWEEN'])} {number()} AND {number()}",
        lambda: f"{number()} IS {rng.choice(['', 'NOT '])}NULL",
    ])()


@pytest.mark.parametrize("seed", range(20))
def test_random(seed):
    rng = random.Random(seed)
    value = lambda: rng.choice([None, -3, -1, 0, 1, 2, 5, 9])
    tables = {"a": (["x", "y"], [[value(), value()] for _ in range(15)]),
              "b": (["x", "z"], [[value(), value()] for _ in range(12)])}
    for _ in range(12):
        kind = rng.choice(["JOIN", "LEFT JOIN"])
        on = rng.choice(["a.x = b.x", "a.y = b.z AND " + condition(rng, 1), condition(rng, 2)])
        check(f"SELECT a.x, a.y, b.x, b.z FROM a {kind} b ON {on} WHERE {condition(rng, 2)}", tables=tables)
        check(f"SELECT a.y AS g, COUNT(*), COUNT(b.z), SUM(b.z), MIN(a.x) FROM a {kind} b ON {on} "
              f"GROUP BY a.y ORDER BY g DESC", ordered=True, tables=tables)


@pytest.mark.parametrize("kind", ["JOIN", "LEFT JOIN"])
def test_large_join(kind):
    rng = random.Random(1)
    tables = {"a": (["id", "k"], [[i, rng.randrange(30000)] for i in range(20000)]),
              "b": (["k", "v"], [[rng.randrange(30000), i] for i in range(20000)])}
    start = time.time()
    check(f"SELECT COUNT(*), COUNT(b.v), SUM(b.v), SUM(a.id) FROM a {kind} b ON b.k = a.k AND b.v > 10",
          tables=tables)
    assert time.time() - start < 15
