Implement `expand` in `recurrence.py` in the current directory. Run `python -m pytest -q` to check your work; the existing tests are not complete.

`expand(rule, start, window_start, window_end)` returns the sorted list of `datetime.date` objects on which an event occurs within `[window_start, window_end]` (both ends included). `start` is the event's first date. `rule` is a dict:

- `freq` (required): "daily", "weekly" or "monthly".
- `interval` (default 1): every n-th day, week or month.
- `byweekday` (weekly only, default: the weekday of `start`): list of 0=Monday .. 6=Sunday. Weeks begin on Monday and are counted from the week containing `start`. Dates before `start` are never occurrences.
- `monthly`: the day of month of `start`; in months that are too short, the last day of that month is used instead (later months go back to the original day).
- `count`: total number of occurrences of the series, counted from `start` (occurrences outside the window and excluded dates count too).
- `until`: last date (included) on which an occurrence may happen.
- `exclude`: dates to leave out of the result.
- `move`: dict {original date: new date}. That occurrence happens on the new date instead; the window applies to the new date. A key that is not an occurrence is ignored. If an original date is also in `exclude`, it is left out. A date appears only once in the result.

`ValueError` is raised for an unknown `freq`, `interval < 1`, `count < 0`, both `count` and `until` given, or a `byweekday` value outside 0..6. An empty `byweekday` list also raises `ValueError`.
