"""Hands out addresses 0 .. pool_size-1 to clients."""


class LeaseAllocator:
    def __init__(self, pool_size, reservations=None, lease_time=3600,
                 offer_time=30, quarantine_time=600):
        self.reservations = dict(reservations or {})  # client -> address
        self.lease_time = lease_time
        self.offer_time = offer_time
        self.quarantine_time = quarantine_time
        self.slots = [
            {"state": "free", "client": None, "until": 0, "last": None}
            for _ in range(pool_size)
        ]

    def _expire(self, now):
        for slot in self.slots:
            if slot["state"] != "free" and slot["until"] <= now:
                slot["state"] = "free"
                slot["client"] = None

    def _held(self, client):
        for address, slot in enumerate(self.slots):
            if slot["client"] == client and slot["state"] in ("offered", "leased"):
                return address
        return None

    def _usable(self, client, address):
        owners = [c for c, a in self.reservations.items() if a == address]
        return not owners or client in owners

    def _choose(self, client):
        if client in self.reservations:
            address = self.reservations[client]
            return address if self.slots[address]["state"] == "free" else None
        for address, slot in enumerate(self.slots):
            if (slot["last"] == client and slot["state"] == "free"
                    and self._usable(client, address)):
                return address
        for address, slot in enumerate(self.slots):
            if slot["state"] == "free" and self._usable(client, address):
                return address
        return None

    def discover(self, client, now):
        """Offer an address; returns it, or None if there is none."""
        self._expire(now)
        address = self._held(client)
        if address is not None:
            if self.slots[address]["state"] == "offered":
                self.slots[address]["until"] = now + self.offer_time
            return address
        address = self._choose(client)
        if address is not None:
            self.slots[address].update(
                state="offered", client=client, until=now + self.offer_time)
        return address

    def request(self, client, address, now):
        """Take or renew a lease. Returns whether it was granted."""
        self._expire(now)
        if not 0 <= address < len(self.slots):
            return False
        slot = self.slots[address]
        mine = slot["state"] in ("offered", "leased") and slot["client"] == client
        free = (slot["state"] == "free"
                and self._usable(client, address)
                and self._held(client) is None
                and self.reservations.get(client, address) == address)
        if not (mine or free):
            return False
        slot.update(state="leased", client=client,
                    until=now + self.lease_time, last=client)
        return True

    def release(self, client, address, now):
        self._expire(now)
        if not 0 <= address < len(self.slots):
            return False
        slot = self.slots[address]
        if slot["state"] != "leased" or slot["client"] != client:
            return False
        slot.update(state="free", client=None)
        return True

    def decline(self, client, address, now):
        """The client found the address in use: keep it out of service for a while."""
        self._expire(now)
        if not 0 <= address < len(self.slots):
            return False
        slot = self.slots[address]
        if slot["state"] not in ("offered", "leased") or slot["client"] != client:
            return False
        slot.update(state="quarantine", client=None,
                    until=now + self.quarantine_time, last=None)
        return True

    def active(self, now):
        """The number of leased addresses."""
        self._expire(now)
        return sum(slot["state"] == "leased" for slot in self.slots)
