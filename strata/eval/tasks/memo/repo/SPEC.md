# Incremental engine

An `Engine` holds named inputs and derived functions. It returns up-to-date results
while running as few functions as the rules below allow.

```python
from memo import Engine, CycleError

engine = Engine()

@engine.derived
def scaled(q, factor):
    return q.input("price") * factor

engine.set("price", 10)
engine.get(scaled, 2)          # 20
```

## API

- `engine.derived(fn)` registers `fn(q, arg)` and returns it. `arg` is hashable. A
  *result* belongs to one pair of function and argument.
- `engine.set(name, value)` sets an input. `engine.remove(name)` removes it
  (removing a missing input does nothing).
- `engine.get(fn, arg)` returns the result.
- Inside a function, `q.input(name)` reads an input (`KeyError(name)` if it is not set)
  and `q.get(fn, arg)` reads another result.

Functions are deterministic: what one does depends only on what it reads through `q`.
Values are immutable.

## The same, or not

Two values are *the same* if `type(a) is type(b)` and `a == b`, so `1`, `1.0` and
`True` all differ. Two exceptions are the same if they have the same type and equal
`args`. A value is never the same as an exception, and a missing input is never the
same as a set one.

## When functions run

1. `get` returns what computing everything from scratch would return.
2. A function runs for an argument only if it has no stored result, or if something it
   read during its last run is not the same now as what it saw then. An input that was
   changed and then changed back before anyone looked is the same.
3. To decide this, go through what the last run read, in the order it first read them.
   For each one, bring it up to date (a result, by these same rules), then compare it
   with what was seen. Stop at the first difference and run the function. Nothing after
   that point is looked at, so nothing after it may run because of this check.
4. Functions run only when a `get` or `q.get` needs them. `set` and `remove` never run
   anything.
5. If a function raises, the exception is its result. `get` raises that same object
   again until the function next runs. `q.get` raises it in the caller, which may catch
   it, and `q.input` of a missing input may be caught too. A caught read is still a
   read.

## Cycles and writes

- A function that needs its own result, directly or through others, makes `q.get` raise
  `CycleError`. Functions never catch it, so it comes out of `engine.get`. Every result
  that was being brought up to date at that moment (the one you asked for and everything
  between it and the cycle) is then forgotten, as if it had never run. Results that
  were already finished are kept.
- Only real cycles count. Something that was a cycle only with old inputs, or that only
  looks like one in what earlier runs read, is not a cycle.
- `set` and `remove` raise `RuntimeError` while a function is running.

## Size and speed

- Chains can be long. After a chain has been built one link at a time (get link 0, then
  link 1, and so on to link 30,000), changing the input under link 0 and getting the top
  must work under Python's default recursion limit. Do not change the limit and do not
  start threads.
- `get` must not spend time on parts of the graph under which nothing has been set since
  they were last brought up to date. Example: 20,000 results read one input each and are
  summed by a tree of results. Then 3,000 rounds of "set one input, get the top" must
  take a few seconds at most, whether or not the input is one the tree uses.
