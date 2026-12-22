`loggroup.py` in the current directory summarises a log file and gets much of it wrong. Make `summarise(lines)` follow this specification. Run `python -m pytest -q` to check your work; the existing tests are not complete.

A record starts with a line `<timestamp> <LEVEL> <message>` where the timestamp is ISO 8601 `YYYY-MM-DDTHH:MM:SS`, optionally with a fraction, followed by `Z` or `+HH:MM` / `-HH:MM`, and LEVEL is DEBUG, INFO, WARN, ERROR or FATAL. Every other line continues the previous record; continuation lines before the first record are ignored. Lines may end with "\n" or "\r\n".

`summarise(lines)` takes any iterable of lines (read it once) and returns:
- "levels": `{level: number of records}`, only levels that occur;
- "hours": `{"YYYY-MM-DDTHH": count}` of ERROR and FATAL records by UTC hour, keys in chronological order;
- "errors": list of `{"message", "count", "first", "last", "trace"}` for ERROR and FATAL records, grouped by normalised message. Normalising the first line of the message: replace every UUID (8-4-4-4-12 hex digits, any case) with `<id>`, then every hexadecimal number starting with `0x` with `<hex>`, then every run of digits with `<n>`. "first"/"last" are the earliest and latest time of the group as `YYYY-MM-DDTHH:MM:SSZ` (UTC, fraction dropped). Records may be out of order. "trace" is the list of continuation lines, without line endings and without empty lines, of the earliest record of the group (the first seen if tied). Groups are sorted by count (highest first), then by "first", then by message.
