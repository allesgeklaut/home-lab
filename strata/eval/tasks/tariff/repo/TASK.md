# Rebuild the parking fee

`fee(stay)` takes a stay and returns the price in cents, as an int.

```python
fee({"vehicle": "car", "in": "2026-03-04T17:35", "out": "2026-03-04T21:10",
     "member": False, "lost": False})
```

- `vehicle` is `car`, `van`, `moto` or `ev`. `in` and `out` are local times to the
  minute, `out` after `in`. There are no clock changes to think about.
- `member`: a member card was shown. `lost`: the ticket was lost.

What you have:

- `records.csv`: 2500 bills the old program printed. All of them are correct, and
  they are the only reliable source.
- `leaflet.md`: a customer leaflet from some years ago. The ideas mostly still hold,
  but amounts and details have changed since, and it does not mention everything.
- `holidays.txt`: the public holidays the program knew.

Your function is checked on many stays that are not in the file, including ones close
to every boundary, so fit the rules, not the rows.
