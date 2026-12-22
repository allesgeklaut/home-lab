The small calculator in the `calc/` package supports `+ - * /` and parentheses. Extend it as specified below. Run `python -m pytest -q` to check your work; the existing tests are not complete.

`calc.evaluate(text, variables=None)` returns a number. `variables` is an optional dict that assignments update in place.

- Numbers: integers and decimals such as `3`, `3.5`, `.5`.
- Operators, from weakest to strongest binding: `+ -`; then `* / %`; then unary `-` and `+`; then `^` (power).
- `^` is right associative: `2^3^2` is `2^9`. Power binds stronger than unary minus on its left: `-2^2` is `-4`. The exponent may itself have a unary sign: `2^-1` is `0.5`.
- All other binary operators are left associative. `%` follows Python's `%`.
- Functions: `min(a, ...)` and `max(a, ...)` take one or more arguments, `abs(x)` exactly one.
- Variables: names match `[A-Za-z_][A-Za-z0-9_]*`. `name = expression` at the start of the input stores the value and returns it. Assignment anywhere else is an error. Function names cannot be assigned.
- Every problem raises `calc.CalcError`: unknown character, syntax error, missing or extra parentheses, unknown variable or function, wrong argument count, division or modulo by zero. `CalcError.position` is the 0-based index in `text` of the offending token (for unexpected end of input: `len(text)`; for division or modulo by zero: the operator; for wrong argument count or unknown function or variable: the name).
