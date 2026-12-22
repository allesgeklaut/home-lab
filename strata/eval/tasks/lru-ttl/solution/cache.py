from collections import OrderedDict


class Cache:
    def __init__(self, capacity, clock):
        self.capacity = capacity
        self.clock = clock
        self.data = OrderedDict()

    def _purge(self):
        now = self.clock()
        for key in [k for k, (_, e) in self.data.items() if e is not None and now >= e]:
            del self.data[key]

    def set(self, key, value, ttl=None):
        self._purge()
        if ttl is not None and ttl <= 0:
            self.data.pop(key, None)
            return
        if key not in self.data and len(self.data) >= self.capacity:
            self.data.popitem(last=False)
        self.data[key] = (value, None if ttl is None else self.clock() + ttl)
        self.data.move_to_end(key)

    def get(self, key, default=None):
        self._purge()
        if key not in self.data:
            return default
        self.data.move_to_end(key)
        return self.data[key][0]

    def peek(self, key, default=None):
        self._purge()
        return self.data[key][0] if key in self.data else default

    def delete(self, key):
        self._purge()
        if key in self.data:
            del self.data[key]
            return True
        return False

    def keys(self):
        self._purge()
        return list(self.data)

    def __len__(self):
        self._purge()
        return len(self.data)
