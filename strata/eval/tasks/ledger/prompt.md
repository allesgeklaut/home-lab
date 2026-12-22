`ledger.py` in the current directory splits shared expenses and gets cents wrong. Make it follow this specification. Run `python -m pytest -q` to check your work; the existing tests are not complete.

All amounts are decimal strings such as "12.34", "12" or "-3.5" (at most two decimals). Results are strings with exactly two decimals. Never use binary floating point for money.

`Ledger()`:
- `add(payer, amount, split)`: `amount` must be positive. `split` is one of
  - a list of distinct names (equal shares): leftover cents go one each to the participants first in alphabetical order;
  - a dict `{name: percent}` with percents as strings or ints that sum to exactly 100 (decimals allowed): each share is rounded down to whole cents, then leftover cents go one each to the largest discarded fractions, ties broken by name.
  The payer need not take part. `ValueError` for: non-positive amount, more than two decimals, empty or duplicate list, negative percent, percents not summing to 100. A failed `add` changes nothing.
- `balances()`: `{name: balance}` for everyone who ever appeared; positive means the others owe them.
- `settle()`: list of `(debtor, creditor, amount)`. Repeatedly the person who owes the most pays the person who is owed the most (ties by name), as much as the smaller of the two amounts, until all balances are zero.
