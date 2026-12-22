import asyncio

import pytest

from runner import Retryable, run_all


def run(coroutine):
    return asyncio.run(asyncio.wait_for(coroutine, 5))


def returning(value, delay=0.0):
    async def job():
        await asyncio.sleep(delay)
        return value
    return job


def failing(*errors, then="ok"):
    queue = list(errors)

    async def job():
        await asyncio.sleep(0)
        if queue:
            raise queue.pop(0)
        return then
    return job


def test_order_and_generator():
    results = run(run_all((returning(i, 0.02 * (3 - i)) for i in range(4)), limit=4))
    assert [(r.ok, r.value, r.attempts) for r in results] == [(True, i, 1) for i in range(4)]
    assert run(run_all([])) == []


def test_limit_and_start_order():
    running, peak, started = 0, 0, []

    def make(i):
        async def job():
            nonlocal running, peak
            started.append(i)
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0.01)
            running -= 1
        return job

    run(run_all([make(i) for i in range(9)], limit=3))
    assert peak == 3 and started == list(range(9))
    with pytest.raises(ValueError):
        run(run_all([returning(1)], limit=0))


def test_retry_and_backoff():
    waits = []

    async def sleep(seconds):
        waits.append(seconds)

    results = run(run_all([failing(Retryable(), Retryable(), Retryable()), failing(KeyError("x"))],
                          retries=3, backoff=0.5, sleep=sleep))
    assert waits == [0.5, 1.0, 2.0]
    assert (results[0].ok, results[0].value, results[0].attempts) == (True, "ok", 4)
    assert not results[1].ok and isinstance(results[1].error, KeyError) and results[1].attempts == 1


def test_retries_run_out():
    async def sleep(seconds):
        pass

    result = run(run_all([failing(Retryable("1"), Retryable("2"), Retryable("3"))], retries=1, sleep=sleep))[0]
    assert not result.ok and str(result.error) == "2" and result.attempts == 2


def test_timeout_is_retried():
    waits = []

    async def sleep(seconds):
        waits.append(seconds)

    result = run(run_all([returning(1, delay=1)], retries=2, timeout=0.02, sleep=sleep))[0]
    assert not result.ok and isinstance(result.error, TimeoutError) and result.attempts == 3
    assert waits == [1.0, 2.0]


def test_waiting_frees_the_slot():
    async def main():
        release = asyncio.Event()

        async def sleep(seconds):
            await release.wait()

        async def other():
            release.set()
            return 2

        return await run_all([failing(Retryable()), other], limit=1, retries=1, sleep=sleep)

    assert [r.value for r in run(main())] == ["ok", 2]


def test_fail_fast():
    cleaned = []

    async def slow():
        try:
            await asyncio.sleep(3)
        finally:
            await asyncio.sleep(0.01)
            cleaned.append(True)

    async def boom():
        await asyncio.sleep(0.02)
        raise KeyError("boom")

    results = run(run_all([returning("done"), slow, boom, returning(4)], limit=2, fail_fast=True))
    assert results[0].ok and results[0].value == "done"
    assert isinstance(results[2].error, KeyError)
    assert isinstance(results[1].error, asyncio.CancelledError) and results[1].attempts == 1
    assert cleaned == [True]
    assert len(results) == 4


def test_fail_fast_waits_for_retrying():
    async def main():
        async def forever(seconds):
            await asyncio.sleep(3)

        async def boom():
            await asyncio.sleep(0.01)
            raise KeyError("boom")

        return await run_all([failing(Retryable()), boom], retries=1, sleep=forever, fail_fast=True)

    results = run(main())
    assert isinstance(results[0].error, asyncio.CancelledError) and results[0].attempts == 1


def test_outer_cancel():
    async def main():
        cleaned, started = [], []

        def make(i):
            async def job():
                started.append(i)
                try:
                    await asyncio.sleep(3)
                finally:
                    await asyncio.sleep(0.01)
                    cleaned.append(i)
            return job

        task = asyncio.ensure_future(run_all([make(i) for i in range(4)], limit=2))
        await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return started, sorted(cleaned)

    assert run(main()) == ([0, 1], [0, 1])
