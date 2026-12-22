from collections import OrderedDict


class Cache:
    def __init__(self, capacity, clock):
        self.capacity = capacity
        self.clock = clock
        self.data = OrderedDict()

    def set(self, key, value, ttl=None):
        expiry = self.clock() + ttl if ttl else None
        if len(self.data) >= self.capacity:
            self.data.popitem(last=False)
        self.data[key] = (value, expiry)

    def get(self, key, default=None):
        if key in self.data:
            value, expiry = self.data[key]
            if expiry is None or self.clock() <= expiry:
                return value
        return default

    def peek(self, key, default=None):
        return self.get(key, default)

    def delete(self, key):
        return self.data.pop(key, None) is not None

    def keys(self):
        return list(self.data)

    def __len__(self):
        return len(self.data)
