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
    raise NotImplementedError
