# Spreadsheet engine

Cells are named by a column `A` to `Z` and a row from 1, such as `B12`.

- `set(ref, content)`: `content` is a string. `""` clears the cell, a text starting
  with `=` is a formula, a text that reads as a number (`12`, `-3.5`) is a number,
  anything else is text. A formula with a syntax error raises `ValueError` and leaves
  the sheet unchanged.
- `get(ref)`: the value: a number, a text, `None` for an empty cell, or one of the
  error strings `"#DIV/0!"`, `"#CYCLE!"`, `"#REF!"`, `"#VALUE!"`.
- `raw(ref)`: the content as it is now, `""` for an empty cell.
- `insert_row(row)`, `delete_row(row)`: see below.

## Formulas

Numbers, cell references, `+ - * / ^`, unary `-`, the comparisons `= <> < <= > >=`
(they give 1 or 0), parentheses, spaces anywhere between tokens, and the functions
`SUM MIN MAX AVERAGE COUNT IF`. Function names and references are case-insensitive.
A range such as `A1:C3` (always written top left to bottom right) is only allowed as
a whole argument of a function other than IF. A reversed range, a column beyond Z and
a row 0 are syntax errors.

Precedence, strongest first: unary `-` (so `=-2^2` is 4), `^`, `* /`, `+ -`,
comparisons. All binary operators group from the left.

- An empty cell counts as 0 in arithmetic and comparisons. A text there gives
  `#VALUE!`. A formula that is only a reference to an empty cell is 0.
- `SUM MIN MAX AVERAGE COUNT` take one or more arguments. An argument that is a
  range or a single reference skips empty and text cells. Any other argument is an
  expression and must give a number. `COUNT` counts the numbers. `MIN` and `MAX` of
  no numbers are 0, `AVERAGE` of none is `#DIV/0!`.
- `IF(condition, a, b)` has exactly three arguments and evaluates only the chosen one.
- Errors pass on: the result is the first error met, evaluating left to right. This
  also holds for errors in cells that a function reads.

## Cycles

A formula depends on every reference written in it, including both branches of IF.
Every cell that is part of a cycle has the value `#CYCLE!`. Other cells that read
such a cell treat it as any error. Once the cycle is broken, the values come back.

## Inserting and deleting rows

`insert_row(n)` moves row n and everything below down by one. `delete_row(n)` removes
row n and moves everything below up. References follow their cells:

- A range grows when a row is inserted inside it (below its first row, up to and
  including its last row), and moves when it is inserted at or above its first row.
- A range shrinks when a row inside it is deleted.
- A reference to a deleted cell, or a range whose rows are all deleted, becomes
  `#REF!` in the formula. A formula may contain `#REF!` wherever a reference or
  range was, and `set` accepts it; evaluating it gives `#REF!`.
- Only references change in the text of a formula. Everything else stays as typed.
  A reference or range that changes is written in upper case as a whole.

## Speed

Sheets can be large. Chains of 30,000 formulas must work. Changing a cell must not
recalculate cells that do not depend on it: 3,000 changes on a sheet with 20,000
formulas must take a few seconds at most.
