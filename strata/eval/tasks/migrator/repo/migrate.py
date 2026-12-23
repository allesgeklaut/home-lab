import sqlite3
from pathlib import Path


class MigrationError(Exception):
    pass


def migrate(db_path, directory):
    connection = sqlite3.connect(db_path)
    connection.execute("CREATE TABLE IF NOT EXISTS applied (name TEXT PRIMARY KEY)")
    done = {row[0] for row in connection.execute("SELECT name FROM applied")}
    applied = []
    for path in sorted(Path(directory).glob("*.sql")):
        if path.stem in done:
            continue
        connection.executescript(path.read_text())
        connection.execute("INSERT INTO applied VALUES (?)", (path.stem,))
        connection.commit()
        applied.append(path.stem)
    connection.close()
    return applied


def rollback(db_path, directory, steps=1):
    raise NotImplementedError


def plan(db_path, directory):
    raise NotImplementedError
