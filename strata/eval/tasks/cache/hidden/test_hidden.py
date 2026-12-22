import asyncio

from cache import AsyncCache


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


class Loader:
    """Each call waits until the test answers it."""

    def __init__(self):
        self.calls = []

    async def __call__(self):
        answer = asyncio.get_running_loop().create_future()
        self.calls.append(answer)
        return await answer


async def settle():
    for _ in range(20):
        await asyncio.sleep(0)


def run(test):
    async def bounded():
        await asyncio.wait_for(test(), 5)

    asyncio.run(bounded())


def make(ttl=10, max_size=10):
    clock = Clock()
    return AsyncCache(ttl, max_size, clock), clock, Loader()


async def start(cache, key, loader):
    task = asyncio.ensure_future(cache.get(key, loader))
    await settle()
    return task


async def load(cache, key, value):
    async def loader():
        return value

    return await cache.get(key, loader)


async def cached(cache, key):
    """The cached value, or None when a get would have to load."""
    async def loader():
        return None

    result = await cache.get(key, loader)
    if result is None:
        cache.invalidate(key)
    return result


def test_freshness_counts_from_end_of_load():
    async def test():
        cache, clock, loader = make()
        task = await start(cache, "k", loader)
        clock.now = 100
        loader.calls[0].set_result(1)
        assert await task == 1
        clock.now = 109.9
        assert await cache.get("k", loader) == 1
        clock.now = 110
        task = await start(cache, "k", loader)
        assert len(loader.calls) == 2
        loader.calls[1].set_result(2)
        assert await task == 2

    run(test)


def test_concurrent_gets_share_one_load():
    async def test():
        cache, _, loader = make()
        tasks = [await start(cache, "k", loader) for _ in range(5)]
        assert len(loader.calls) == 1
        loader.calls[0].set_result(7)
        assert await asyncio.gather(*tasks) == [7] * 5

    run(test)


def test_failure_reaches_everyone_and_is_not_cached():
    async def test():
        cache, _, loader = make()
        tasks = [await start(cache, "k", loader) for _ in range(3)]
        loader.calls[0].set_exception(KeyError("gone"))
        results = await asyncio.gather(*tasks, return_exceptions=True)
        assert all(isinstance(r, KeyError) for r in results)
        task = await start(cache, "k", loader)
        assert len(loader.calls) == 2
        loader.calls[1].set_result(1)
        assert await task == 1

    run(test)


def test_cancelling_one_waiter_keeps_the_others():
    async def test():
        cache, _, loader = make()
        first = await start(cache, "k", loader)
        second = await start(cache, "k", loader)
        first.cancel()
        await settle()
        assert first.cancelled()
        assert not loader.calls[0].cancelled()
        loader.calls[0].set_result(3)
        assert await second == 3
        assert await cached(cache, "k") == 3

    run(test)


def test_cancelling_the_last_waiter_cancels_the_loader():
    async def test():
        cache, _, loader = make()
        tasks = [await start(cache, "k", loader) for _ in range(2)]
        for task in tasks:
            task.cancel()
        await settle()
        assert loader.calls[0].cancelled()
        task = await start(cache, "k", loader)
        assert len(loader.calls) == 2
        loader.calls[1].set_result(4)
        assert await task == 4

    run(test)


def test_value_from_a_cancelled_load_is_not_cached():
    async def test():
        cache, _, _ = make()
        release = asyncio.Event()

        async def stubborn():
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()
            return "late"

        first = await start(cache, "k", stubborn)
        first.cancel()
        await settle()
        loader = Loader()
        second = await start(cache, "k", loader)
        assert len(loader.calls) == 1
        release.set()
        await settle()
        assert not second.done()
        loader.calls[0].set_result("new")
        assert await second == "new"
        assert await cached(cache, "k") == "new"

    run(test)


def test_invalidate_during_a_load():
    async def test():
        cache, _, loader = make()
        old = await start(cache, "k", loader)
        cache.invalidate("k")
        new = await start(cache, "k", loader)
        assert len(loader.calls) == 2
        loader.calls[1].set_result("new")
        assert await new == "new"
        loader.calls[0].set_result("old")
        assert await old == "old"
        assert await cached(cache, "k") == "new"

    run(test)


def test_old_load_ending_does_not_disturb_the_new_one():
    async def test():
        cache, _, loader = make()
        old = await start(cache, "k", loader)
        cache.invalidate("k")
        new = await start(cache, "k", loader)
        loader.calls[0].set_result("old")
        assert await old == "old"
        third = await start(cache, "k", loader)
        assert len(loader.calls) == 2
        loader.calls[1].set_result("new")
        assert await asyncio.gather(new, third) == ["new", "new"]

    run(test)


def test_set_during_a_load():
    async def test():
        cache, _, loader = make()
        task = await start(cache, "k", loader)
        cache.set("k", "set")
        assert await cache.get("k", loader) == "set"
        loader.calls[0].set_result("loaded")
        assert await task == "loaded"
        assert await cached(cache, "k") == "set"

    run(test)


def test_least_recently_used_is_dropped():
    async def test():
        cache, _, _ = make(max_size=2)
        cache.set("a", 1)
        cache.set("b", 2)
        assert await cached(cache, "a") == 1
        cache.set("c", 3)
        assert len(cache) == 2
        assert await cached(cache, "a") == 1
        assert await cached(cache, "c") == 3

    run(test)


def test_expired_values_go_before_fresh_ones():
    async def test():
        cache, clock, _ = make(max_size=2)
        cache.set("a", 1)
        clock.now = 5
        cache.set("b", 2)
        assert await cached(cache, "a") == 1
        clock.now = 12
        cache.set("c", 3)
        assert await cached(cache, "b") == 2
        assert await cached(cache, "c") == 3

    run(test)


def test_running_loads_do_not_count():
    async def test():
        cache, _, loader = make(max_size=1)
        cache.set("a", 1)
        task = await start(cache, "b", loader)
        assert len(cache) == 1
        assert await cached(cache, "a") == 1
        loader.calls[0].set_result(2)
        assert await task == 2
        assert len(cache) == 1
        assert await cached(cache, "b") == 2

    run(test)


def test_length_counts_fresh_values_only():
    async def test():
        cache, clock, _ = make()
        cache.set("a", 1)
        clock.now = 5
        cache.set("b", 2)
        clock.now = 10
        assert len(cache) == 1

    run(test)


def test_loader_may_use_the_cache():
    async def test():
        cache, _, _ = make()

        async def outer():
            return await load(cache, "inner", 1) + 1

        assert await cache.get("outer", outer) == 2
        assert len(cache) == 2

    run(test)
