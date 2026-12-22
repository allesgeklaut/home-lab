Build a small spreadsheet engine in `sheet.py` in the current directory. Run `python -m pytest -q` to check your work; the existing tests are not complete.

`Sheet()` with:
- `set(cell, content)`: `cell` is a name from A1 to Z99 (upper case), otherwise `ValueError`. `content` is a string: "" clears the cell; a text starting with "=" is a formula; a text that is a number (such as "5", "-2.5") is a number; anything else is plain text.
- `get(cell)`: the value: `None` for an empty cell, a `float` for numbers and formula results, a `str` for plain text, or an error string.
- `on_change(callback)`: after each `set`, call `callback(sorted list of cells whose value changed)` once, if any value changed. Order the list as Python sorts the names.

Formulas support numbers, cell references, `+ - * /`, unary minus, parentheses, and the functions `SUM`, `MIN`, `MAX`, `COUNT`, `AVG` with one or more comma separated arguments, each an expression or a range such as `A1:B3` (any two corners). Spaces are allowed between tokens.
- In arithmetic an empty cell counts as 0; a text cell gives "#VALUE!".
- Functions look only at numbers: empty and text cells reached through a range or a direct reference argument are ignored. `SUM` of nothing is 0, `COUNT` counts the numbers, `MIN`, `MAX` and `AVG` of nothing give "#DIV/0!".
- Division by zero gives "#DIV/0!". A formula that cannot be parsed, has an unknown function or a reference outside A1..Z99 gives "#PARSE!". A range outside a function is a parse error.
- Cells that are part of a reference cycle, or depend on one, have the value "#CYCLE!". They recover when the cycle is broken.
- An error value in a referenced cell propagates to the formula (also through ranges, and also for `COUNT`). If several errors are referenced, the first one in reading order of the formula (ranges row by row) wins.
- Values are always up to date after `set`. A chain of 2000 dependent cells must work.
