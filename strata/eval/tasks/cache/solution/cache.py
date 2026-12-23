"""A small async cache. See SPEC.md."""

import asyncio
import time
from collections import OrderedDict


class _Load:
    def __init__(self):
        self.task = None
        self.waiters = 0


class AsyncCache:
    def __init__(self, ttl, max_size, clock=time.monotonic):
        self.ttl = ttl
        self.max_size = max_size
        self.clock = clock
        self._values = OrderedDict()  # key -> (stored, value), oldest use first
        self._loads = {}  # key -> the load whose result may still be cached

    def _fresh(self, stored):
        return self.clock() - stored < self.ttl

    def _drop_expired(self):
        for key in [k for k, (s, _) in self._values.items() if not self._fresh(s)]:
            del self._values[key]

    def _store(self, key, value):
        self._values.pop(key, None)
        self._values[key] = (self.clock(), value)
        self._drop_expired()
        while len(self._values) > self.max_size:
            self._values.popitem(last=False)

    async def get(self, key, loader):
        if key in self._values:
            stored, value = self._values[key]
            if self._fresh(stored):
                self._values.move_to_end(key)
                return value
            del self._values[key]
        load = self._loads.get(key)
        if load is None:
            load = self._loads[key] = _Load()
            load.task = asyncio.ensure_future(self._run(key, loader, load))
        load.waiters += 1
        try:
            return await asyncio.shield(load.task)
        finally:
            load.waiters -= 1
            if not load.waiters and not load.task.done():
                if self._loads.get(key) is load:
                    del self._loads[key]
                load.task.cancel()

    async def _run(self, key, loader, load):
        try:
            value = await loader()
            if self._loads.get(key) is load:
                self._store(key, value)
            return value
        finally:
            if self._loads.get(key) is load:
                del self._loads[key]

    def invalidate(self, key):
        self._values.pop(key, None)
        self._loads.pop(key, None)

    def set(self, key, value):
        self._loads.pop(key, None)
        self._store(key, value)

    def __len__(self):
        self._drop_expired()
        return len(self._values)
