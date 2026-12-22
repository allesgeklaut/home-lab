"""Hands out addresses 0 .. pool_size-1 to clients."""

from heapq import heapify, heappop, heappush


class LeaseAllocator:
    def __init__(self, pool_size, reservations=None, lease_time=3600,
                 offer_time=30, quarantine_time=600):
        self.reservations = dict(reservations or {})
        self.lease_time = lease_time
        self.offer_time = offer_time
        self.quarantine_time = quarantine_time
        self.size = pool_size
        self.state = ["free"] * pool_size
        self.client = [None] * pool_size
        self.until = [0] * pool_size
        self.last = [None] * pool_size
        self.owners = {}
        for client, address in self.reservations.items():
            self.owners.setdefault(address, set()).add(client)
        self.free = [a for a in range(pool_size) if a not in self.owners]
        heapify(self.free)
        self.queued = set(self.free)
        self.returning = {}  # client -> heap of free addresses it had last
        self.held = {}  # client -> address
        self.timers = []  # (until, address); stale entries are skipped
        self.leased = 0

    def _set(self, address, state, client, until):
        if self.state[address] == "leased":
            self.leased -= 1
        owner = self.client[address]
        if owner is not None and self.held.get(owner) == address:
            del self.held[owner]
        self.state[address] = state
        self.client[address] = client
        self.until[address] = until
        if state == "leased":
            self.leased += 1
        if state == "free":
            if address not in self.owners and address not in self.queued:
                heappush(self.free, address)
                self.queued.add(address)
            if self.last[address] is not None:
                heappush(self.returning.setdefault(self.last[address], []), address)
        else:
            heappush(self.timers, (until, address))
            if client is not None:
                self.held[client] = address

    def _expire(self, now):
        while self.timers and self.timers[0][0] <= now:
            until, address = heappop(self.timers)
            if self.state[address] != "free" and self.until[address] == until:
                self._set(address, "free", None, 0)

    def _usable(self, client, address):
        owners = self.owners.get(address)
        return not owners or client in owners

    def _choose(self, client):
        if client in self.reservations:
            address = self.reservations[client]
            return address if self.state[address] == "free" else None
        mine = self.returning.get(client, [])
        while mine:
            address = mine[0]
            if (self.state[address] == "free" and self.last[address] == client
                    and self._usable(client, address)):
                return address
            heappop(mine)
        while self.free:
            address = self.free[0]
            if self.state[address] == "free":
                return address
            heappop(self.free)
            self.queued.discard(address)
        return None

    def discover(self, client, now):
        self._expire(now)
        address = self.held.get(client)
        if address is not None:
            if self.state[address] == "offered":
                self._set(address, "offered", client, now + self.offer_time)
            return address
        address = self._choose(client)
        if address is not None:
            self._set(address, "offered", client, now + self.offer_time)
        return address

    def request(self, client, address, now):
        self._expire(now)
        if not 0 <= address < self.size:
            return False
        mine = (self.state[address] in ("offered", "leased")
                and self.client[address] == client)
        free = (self.state[address] == "free"
                and self._usable(client, address)
                and client not in self.held
                and self.reservations.get(client, address) == address)
        if not (mine or free):
            return False
        self.last[address] = client
        self._set(address, "leased", client, now + self.lease_time)
        return True

    def release(self, client, address, now):
        self._expire(now)
        if not 0 <= address < self.size:
            return False
        if self.state[address] != "leased" or self.client[address] != client:
            return False
        self._set(address, "free", None, 0)
        return True

    def decline(self, client, address, now):
        self._expire(now)
        if not 0 <= address < self.size:
            return False
        if (self.state[address] not in ("offered", "leased")
                or self.client[address] != client):
            return False
        self.last[address] = None
        self._set(address, "quarantine", None, now + self.quarantine_time)
        return True

    def active(self, now):
        self._expire(now)
        return self.leased
