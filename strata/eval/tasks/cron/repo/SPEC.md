# next_runs(expr, tz, after, count)

Returns the first `count` run times of a cron job **strictly after** `after`, as a
list of timezone-aware UTC datetimes, ascending and without duplicates.

- `expr`: five fields, `minute hour day-of-month month day-of-week`
- `tz`: an IANA time zone name; the schedule is in its local wall-clock time
- `after`: a timezone-aware datetime in any zone

## Fields

Each field is a comma separated list of: `*`, a number, a range `a-b`, `*/n` or
`a-b/n`. A step counts from the start of its range (`*/n` from the field's lowest
value). Ranges: minute 0-59, hour 0-23, day 1-31, month 1-12, weekday 0-7 where
both 0 and 7 are Sunday. Numbers only, no names.

## Which days match

If the day-of-month field and the day-of-week field are both restricted, a day
matches when **either** matches. A field is restricted unless it starts with `*`.
Otherwise both must match.

## Clock changes

- If the hour field starts with `*`, the job runs at every real instant whose local
  time matches: twice in a repeated hour, never in a skipped one.
- Otherwise the job has fixed times:
  - a local time that occurs twice runs only the first time;
  - local times that are skipped run at the instant the clocks jump forward, once,
    however many of them fall into the gap.

## Errors and speed

Raise `ValueError` for a wrong number of fields, a value out of range, a step of 0,
a range running backwards, and for an expression that can never match, such as
`0 0 30 2 *`.

Every call with `count` up to 100 has to finish within a second, also for rare
schedules such as `0 0 29 2 *`.
