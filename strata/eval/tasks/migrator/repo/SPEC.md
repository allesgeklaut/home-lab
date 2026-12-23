# migrate.py

A migration is a file `<name>.sql` in the migrations directory: `<name>` is its id.
An optional first section ends at a line reading exactly `-- down`; what follows it is
the script that undoes the migration.

A migration may declare dependencies with lines `-- depends: <name>[, <name>...]`
anywhere before `-- down`.

## API (keep these names)

`migrate(db_path, directory) -> list[str]`
    Applies all pending migrations and returns their names in the order applied.

`rollback(db_path, directory, steps=1) -> list[str]`
    Undoes the last `steps` applied migrations, latest first, and returns their names.
    Asking for more steps than were applied rolls back all of them.

`plan(db_path, directory) -> list[str]`
    What `migrate` would apply, in order, without changing anything: it must not even
    create the database file.

All three raise `MigrationError` for every problem described here.

## Rules

1. A migration runs after everything it depends on. Among those that could run next,
   the alphabetically first one goes first.
2. A dependency that does not exist, or a dependency cycle, is an error, found before
   anything is applied.
3. Each migration is atomic, schema changes included: if any statement fails, nothing
   of that migration stays. Migrations applied before it in the same call stay applied.
4. The database records each applied migration with a SHA-256 of its file. If an
   applied file has changed or is gone, `migrate` and `plan` raise and apply nothing.
5. `rollback` is atomic per migration too. A migration without a `-- down` section
   cannot be rolled back: if any of the migrations to be undone lacks one, raise before
   undoing anything.
6. A `;` inside a string literal or a comment does not end a statement. Triggers with
   `BEGIN ... END` bodies must work.
