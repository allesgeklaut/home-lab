# AsyncCache

`AsyncCache(ttl, max_size, clock)` caches the results of async loaders. `clock()`
returns the current time in seconds. Everything runs on one asyncio event loop.

## get(key, loader)

`await cache.get(key, loader)` returns the value for `key`. `loader` is an async
function without arguments.

1. A fresh cached value is returned without calling `loader`. A value is fresh while
   `clock() - stored < ttl`, where `stored` is the time its load **finished**.
2. While a load for a key is running, further `get` calls for that key wait for that
   load. Their `loader` is not called.
3. If the load raises, every caller waiting for it gets the exception and nothing is
   cached.
4. Cancelling one waiting `get` does not affect the others. When the last waiting
   caller is cancelled, the loader is cancelled too, and a later `get` starts a new
   load. If the cancelled loader returns a value anyway, it is not cached.

## invalidate(key)

Forgets the cached value. If a load for the key is running, callers already waiting
for it still get its result, but the result is not cached, and `get` calls made after
`invalidate` start a new load.

## set(key, value)

Stores a value, fresh from now. A running load for the key is treated as by
`invalidate`: it must never overwrite the value that was set.

## Size

At most `max_size` values are cached. When storing would exceed that, expired values
are dropped first, then the least recently used one. A value is used when it is
stored or returned from the cache by `get`. Running loads do not count towards the
size and are never dropped.

`len(cache)` is the number of fresh cached values.
