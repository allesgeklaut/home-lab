import hashlib
import re
import sqlite3
from pathlib import Path


class MigrationError(Exception):
    pass


def _load(directory):
    found = {}
    for path in Path(directory).glob("*.sql"):
        data = path.read_bytes()
        lines = data.decode().splitlines(keepends=True)
        marks = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == "-- down"]
        up = "".join(lines[: marks[0]] if marks else lines)
        down = "".join(lines[marks[0] + 1 :]) if marks else None
        depends = []
        for match in re.finditer(r"^-- depends:(.*)$", up, re.M):
            depends += [d.strip() for d in match[1].split(",") if d.strip()]
        found[path.stem] = (up, down, depends, hashlib.sha256(data).hexdigest())
    return found


def _order(found):
    for name, (_, _, depends, _) in found.items():
        for need in depends:
            if need not in found:
                raise MigrationError(f"{name}: unknown dependency {need}")
    order, placed = [], set()
    while len(order) < len(found):
        ready = sorted(n for n in found if n not in placed and set(found[n][2]) <= placed)
        if not ready:
            raise MigrationError("dependency cycle")
        order.append(ready[0])
        placed.add(ready[0])
    return order


def _statements(script):
    buffer = ""
    for piece in re.split("(;)", script):
        buffer += piece
        if piece == ";" and sqlite3.complete_statement(buffer):
            yield buffer
            buffer = ""
    if re.sub(r"--[^\n]*|/\*.*?\*/", "", buffer, flags=re.S).strip():
        yield buffer


def _applied(connection):
    if not connection.execute("SELECT 1 FROM sqlite_master WHERE name = 'applied'").fetchone():
        return []
    return connection.execute("SELECT name, hash FROM applied ORDER BY seq").fetchall()


def _pending(applied, found):
    order = _order(found)
    for name, digest in applied:
        if name not in found or found[name][3] != digest:
            raise MigrationError(f"{name} changed or missing")
    done = {name for name, _ in applied}
    return [n for n in order if n not in done]


def _atomic(connection, script, record, values):
    try:
        connection.execute("BEGIN")
        for statement in _statements(script):
            connection.execute(statement)
        connection.execute(record, values)
        connection.execute("COMMIT")
    except sqlite3.Error as error:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise MigrationError(str(error)) from error


def plan(db_path, directory):
    found = _load(directory)
    if not Path(db_path).exists():
        return _order(found)
    connection = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        return _pending(_applied(connection), found)
    finally:
        connection.close()


def migrate(db_path, directory):
    found = _load(directory)
    connection = sqlite3.connect(db_path, isolation_level=None)
    try:
        pending = _pending(_applied(connection), found)
        connection.execute("CREATE TABLE IF NOT EXISTS applied (seq INTEGER PRIMARY KEY, name TEXT UNIQUE, hash TEXT)")
        for name in pending:
            _atomic(connection, found[name][0], "INSERT INTO applied (name, hash) VALUES (?, ?)", (name, found[name][3]))
        return pending
    finally:
        connection.close()


def rollback(db_path, directory, steps=1):
    found = _load(directory)
    connection = sqlite3.connect(db_path, isolation_level=None)
    try:
        names = [n for n, _ in _applied(connection)][::-1][:steps]
        for name in names:
            if name not in found or found[name][1] is None:
                raise MigrationError(f"{name} cannot be rolled back")
        for name in names:
            _atomic(connection, found[name][1], "DELETE FROM applied WHERE name = ?", (name,))
        return names
    finally:
        connection.close()
