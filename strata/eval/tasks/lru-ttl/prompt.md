The cache in `cache.py` in the current directory misbehaves. Fix it so that it follows this specification exactly. Run `python -m pytest -q` to check your work; the existing tests are not complete.

`Cache(capacity, clock)` where `capacity` is a positive int and `clock()` returns the current time in seconds.

- `set(key, value, ttl=None)`: stores the value. With `ttl=None` it never expires, otherwise it expires at `clock() + ttl`: it is expired once `clock() >= expiry`. A `ttl <= 0` removes any existing entry for the key and stores nothing. Setting an existing key replaces value and expiry, and makes it the most recently used.
- `get(key, default=None)`: returns the value and makes the key the most recently used. A missing or expired key returns `default`.
- `peek(key, default=None)`: like `get` but does not change the usage order.
- `delete(key)`: returns True if a live entry was removed, otherwise False.
- `len(cache)`: number of live (not expired) entries.
- `keys()`: list of live keys, least recently used first.
- When a `set` of a new key would exceed the capacity, expired entries are discarded first. Only if there are still `capacity` live entries is the least recently used one evicted.
