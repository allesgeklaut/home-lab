import asyncio


class Retryable(Exception):
    """Raised by a job when trying again may help."""


class Result:
    def __init__(self, ok, value=None, error=None, attempts=0):
        self.ok, self.value, self.error, self.attempts = ok, value, error, attempts


async def run_all(jobs, *, limit=4, retries=0, timeout=None, backoff=1.0,
                  fail_fast=False, sleep=asyncio.sleep):
    """Run `jobs`, each a zero-argument callable returning a new coroutine.

    Returns one Result per job, in the order of `jobs` (any iterable).

    * At most `limit` attempts run at the same time; `limit` below 1 is a ValueError.
      Jobs get their first attempt in the order given.
    * An attempt that takes longer than `timeout` seconds is cancelled and counts as
      failed with a TimeoutError. Timeouts and `Retryable` are retried, up to
      `retries` extra attempts. Any other exception is final at once.
    * Before retry number n (1, 2, ...) wait `await sleep(backoff * 2 ** (n - 1))`.
      A job that is waiting does not count towards `limit`. `sleep` is used for
      nothing else.
    * A finished job's Result has ok/value, or ok=False and the last exception as
      `error`; `attempts` is the number of attempts started.
    * With `fail_fast`, the first job to fail for good cancels all others, which are
      waited for; their Result is ok=False with an asyncio.CancelledError as `error`
      (attempts is whatever they had started, possibly 0). Jobs already finished keep
      their results.
    * If `run_all` itself is cancelled, it cancels every running attempt, waits until
      they have finished cleaning up, and lets the cancellation propagate.
    """
    if limit < 1:
        raise ValueError("limit must be at least 1")
    jobs = list(jobs)
    slots = asyncio.Semaphore(limit)
    results = [None] * len(jobs)
    attempts = [0] * len(jobs)
    tasks = []
    stopping = False

    async def one(index, job):
        nonlocal stopping
        while True:
            try:
                async with slots:
                    attempts[index] += 1
                    value = await asyncio.wait_for(job(), timeout)
                results[index] = Result(True, value=value, attempts=attempts[index])
                return
            except (Retryable, TimeoutError) as error:
                if attempts[index] <= retries:
                    await sleep(backoff * 2 ** (attempts[index] - 1))
                    continue
                final = error
            except Exception as error:
                final = error
            results[index] = Result(False, error=final, attempts=attempts[index])
            if fail_fast and not stopping:
                stopping = True
                for other in tasks:
                    if other is not asyncio.current_task():
                        other.cancel()
            return

    tasks.extend(asyncio.ensure_future(one(i, job)) for i, job in enumerate(jobs))
    try:
        if tasks:
            await asyncio.wait(tasks)
    except asyncio.CancelledError:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    return [r if r is not None else Result(False, error=asyncio.CancelledError(), attempts=attempts[i])
            for i, r in enumerate(results)]
