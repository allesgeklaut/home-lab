# Query engine

`run(tables, sql)` runs one SELECT statement and returns a list of tuples.

`tables` maps a table name to `(columns, rows)`: a list of column names and a list of
rows, each a list with one value per column. A value is an `int`, a `str` or `None`
(SQL NULL). A column holds only ints or only strings, apart from NULLs, and a query
never compares or combines an int with a string.

**The result must be what SQLite would return** for the same tables and query.

## Syntax

    SELECT [DISTINCT] item, ...
    FROM table [alias]
    [ [INNER] JOIN table [alias] ON expr | LEFT JOIN table [alias] ON expr ] ...
    [WHERE expr]
    [GROUP BY expr, ...]
    [HAVING expr]
    [ORDER BY expr [ASC|DESC], ...]
    [LIMIT n [OFFSET m]]

- `item` is `*`, `alias.*` or `expr [AS name]`.
- Keywords and function names are case-insensitive. Table, column and alias names are
  written exactly as defined. A table with an alias is referred to by the alias.
- Literals: integers, `'text'` with `''` for a quote, `NULL`.
- Columns: `name` or `table.name`.
- Operators, from strongest to weakest, as in SQLite: unary `-`; `* / %`; `+ -`;
  `< <= > >=`; `= != <> IS [NOT] NULL, [NOT] IN (expr, ...), [NOT] LIKE,
  [NOT] BETWEEN x AND y`; `NOT`; `AND`; `OR`. Parentheses group.
- Aggregates: `COUNT(*)`, `COUNT([DISTINCT] x)`, `SUM`, `MIN`, `MAX`, `AVG`.
- `COALESCE(a, b, ...)`.
- `ORDER BY` may name an output alias. With `DISTINCT` it uses only output aliases.
- In a query with aggregates or GROUP BY, columns outside aggregates are only used
  in the grouped expressions. HAVING only appears together with GROUP BY.
- `AVG` gives a float. It is only selected, ordered by or compared.

## Things to get right

Three-valued logic with NULL, integer division and remainder as in SQLite, division
by zero, NULLs in IN, ordering, grouping and DISTINCT, the ASCII case rules of LIKE,
and aggregates over no rows.

## Errors

Raise `QueryError` for a syntax error, an unknown table or column, an ambiguous column
name and an aggregate in WHERE or ON.

## Speed

A join whose ON condition contains an equality between the two sides must stay fast:
two tables of 20,000 rows each have to join within a few seconds.
