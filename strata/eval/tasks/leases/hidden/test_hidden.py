import random
import signal

import pytest

from allocator import LeaseAllocator
from original import LeaseAllocator as Original


@pytest.fixture(autouse=True)
def bounded():
    """A slow or endless call fails its test instead of stopping the run."""
    def stop(*_):
        raise TimeoutError("too slow")

    signal.signal(signal.SIGALRM, stop)
    signal.alarm(12)
    yield
    signal.alarm(0)


def compare(seed, calls, pool=(1, 8), reserved=0, step=(0, 1, 5, 10), clients=10):
    rng = random.Random(seed)
    for trace in range(150):
        size = rng.randint(*pool)
        names = [f"c{i}" for i in range(clients)]
        reservations = {n: rng.randrange(size) for n in rng.sample(names, reserved)}
        times = {"lease_time": rng.choice([10, 20, 50]), "offer_time": 5,
                 "quarantine_time": rng.choice([5, 15])}
        fast = LeaseAllocator(size, reservations, **times)
        slow = Original(size, reservations, **times)
        now, history, held = 0, [], {}
        for _ in range(120):
            now += rng.choice(step)
            name = rng.choice(calls)
            client = rng.choice(names)
            if name == "active":
                args = (now,)
            elif name == "discover":
                args = (client, now)
            else:
                # Mostly the address the client was offered, sometimes any other.
                address = held.get(client)
                if address is None or rng.random() < 0.35:
                    address = rng.randint(-1, size)
                args = (client, address, now)
            expected = getattr(slow, name)(*args)
            got = getattr(fast, name)(*args)
            history.append((name, args, expected))
            assert got == expected, (trace, size, reservations, times, history[-8:], got)
            if name == "discover" and expected is not None:
                held[client] = expected


BASIC = ["discover", "discover", "request", "request", "release", "active"]


def test_offers_and_leases():
    compare(1, BASIC, step=(0, 1, 2))


def test_expiry_at_the_exact_moment():
    compare(2, BASIC, step=(0, 5, 10, 5))


def test_returning_clients():
    compare(3, ["discover", "request", "request", "release", "release"],
            pool=(3, 6), step=(0, 1, 5), clients=5)


def test_reservations():
    compare(4, BASIC, pool=(3, 8), reserved=3)


def test_declines():
    compare(5, BASIC + ["decline", "decline"])


def test_everything_together():
    compare(6, BASIC + ["decline"], pool=(2, 12), reserved=2, clients=14)


def test_large_pool_is_fast():
    size = 50_000
    allocator = LeaseAllocator(size, {"fixed": 7}, lease_time=10_000)
    for i in range(20_000):
        address = allocator.discover(f"a{i}", i // 100)
        assert allocator.request(f"a{i}", address, i // 100)
    for i in range(0, 20_000, 2):
        assert allocator.release(f"a{i}", allocator.discover(f"a{i}", 300), 300)
    for i in range(20_000):
        address = allocator.discover(f"b{i}", 400)
        assert allocator.request(f"b{i}", address, 400)
        if i % 10 == 0:
            allocator.active(400)
    assert allocator.active(400) == 30_000
    assert allocator.active(20_000) == 0
    assert allocator.discover("late", 20_000) == 0


def test_full_pool_is_fast():
    size = 50_000
    allocator = LeaseAllocator(size, lease_time=100_000, offer_time=100_000)
    for i in range(size):
        assert allocator.request(f"a{i}", i, 0)
    for i in range(30_000):
        assert allocator.discover(f"b{i}", 1) is None
        assert allocator.request(f"a{i}", i, 1)
