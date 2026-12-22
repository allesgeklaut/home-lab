"""A small async cache. See SPEC.md."""

import asyncio
import time


class AsyncCache:
    def __init__(self, ttl, max_size, clock=time.monotonic):
        self.ttl = ttl
        self.max_size = max_size
        self.clock = clock
        self._values = {}  # key -> (stored, value)
        self._loading = {}  # key -> task

    async def get(self, key, loader):
        if key in self._values:
            stored, value = self._values[key]
            if self.clock() - stored <= self.ttl:
                return value
        if key not in self._loading:
            self._loading[key] = asyncio.ensure_future(loader())
        value = await self._loading[key]
        self._loading.pop(key, None)
        self._store(key, value)
        return value

    def invalidate(self, key):
        self._values.pop(key, None)

    def set(self, key, value):
        self._store(key, value)

    def _store(self, key, value):
        self._values[key] = (self.clock(), value)
        if len(self._values) > self.max_size:
            self._values.pop(next(iter(self._values)))

    def __len__(self):
        return len(self._values)
