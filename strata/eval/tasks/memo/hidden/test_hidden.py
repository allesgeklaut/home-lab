import _thread
import random
import sys
import time

import pytest

from memo import CycleError, Engine


# A plain recursive model of the rules: no shortcuts, only for small graphs.
def same(a, b):
    if a[0] != b[0]:
        return False
    if a[0] == "m":
        return True
    if type(a[1]) is not type(b[1]):
        return False
    return a[1].args == b[1].args if a[0] == "e" else a[1] == b[1]


class Model:
    def __init__(self):
        self.inputs, self.memo, self.stack = {}, {}, []

    def set(self, name, value):
        self.inputs[name] = value

    def remove(self, name):
        self.inputs.pop(name, None)

    def read(self, key):
        if key[0] == "input":
            return ("v", self.inputs[key[1]]) if key[1] in self.inputs else ("m", None)
        if key in self.stack:
            raise CycleError(key)
        self.stack.append(key)
        try:
            if key in self.memo:
                result, deps = self.memo[key]
                if all(same(self.read(dep), seen) for dep, seen in deps):
                    return result
            reads = {}
            model = self

            class Query:
                def input(self, name):
                    got = model.read(("input", name))
                    reads.setdefault(("input", name), got)
                    if got[0] == "m":
                        raise KeyError(name)
                    return got[1]

                def get(self, fn, arg):
                    got = model.read((fn, arg))
                    reads.setdefault((fn, arg), got)
                    if got[0] == "e":
                        raise got[1]
                    return got[1]

            try:
                result = ("v", key[0](Query(), key[1]))
            except CycleError:
                raise
            except Exception as error:
                result = ("e", error)
            self.memo[key] = (result, list(reads.items()))
            return result
        except CycleError:
            self.memo.pop(key, None)
            raise
        finally:
            self.stack.pop()

    def get(self, fn, arg):
        result = self.read((fn, arg))
        if result[0] == "e":
            raise result[1]
        return result[1]


def outcome(engine, fn, arg):
    try:
        value = engine.get(fn, arg)
    except CycleError:
        return "cycle"
    except Exception as error:
        return ("raised", type(error).__name__, error.args)
    return ("value", type(value).__name__, value)


def program(seed, log, cycles=False):
    """One random function over inputs x0..x5 and results with smaller (or any) numbers."""
    def node(q, n):
        log.append(n)
        rng = random.Random(seed * 1000 + n)

        def read_input():
            name = f"x{rng.randrange(6)}"
            if rng.random() < 0.3:
                try:
                    return q.input(name)
                except KeyError:
                    return 7
            return q.input(name)

        total = read_input()
        for _ in range(rng.randrange(1, 5)):
            low = rng.randrange(24 if cycles else max(n, 1))
            if n == 0 and not cycles:
                total += read_input()
            elif total % 3 == 0 and rng.random() < 0.6:
                total += read_input()
            elif rng.random() < 0.25:
                try:
                    total += q.get(node, low)
                except (ValueError, KeyError):
                    total += 1
            else:
                total += q.get(node, low)
            total = int(total) % 97
        kind = rng.random()
        if kind < 0.2:
            return total % 2 == 0
        if kind < 0.3:
            return int(total % 2 == 0)
        if total % 11 == 0:
            raise ValueError(total % 3)
        return total % rng.choice((2, 3, 5, 97))
    return node


def differential(seed, steps, cycles=False):
    rng = random.Random(seed)
    model, engine = Model(), Engine()
    expected_log, log = [], []
    expected_node = program(seed, expected_log, cycles)
    node = engine.derived(program(seed, log, cycles))
    for i in range(6):
        value = rng.randrange(6)
        model.set(f"x{i}", value)
        engine.set(f"x{i}", value)
    for step in range(steps):
        choice = rng.random()
        name = f"x{rng.randrange(6)}"
        if choice < 0.35:
            value = rng.choice((0, 1, 2, 3, 4, 5, True, 1.0))
            model.set(name, value)
            engine.set(name, value)
        elif choice < 0.42:
            model.remove(name)
            engine.remove(name)
        else:
            arg = rng.randrange(24)
            del log[:], expected_log[:]
            want = outcome(model, expected_node, arg)
            got = outcome(engine, node, arg)
            assert got == want, f"step {step}: get({arg})"
            assert log == expected_log, f"step {step}: functions run by get({arg})"


@pytest.mark.parametrize("seed", range(30))
def test_random_programs(seed):
    differential(seed, 250)


@pytest.mark.parametrize("seed", range(100, 115))
def test_random_programs_with_cycles(seed):
    differential(seed, 250, cycles=True)


def counting(engine):
    log = []

    def register(fn):
        def wrapper(q, arg):
            log.append(fn.__name__)
            return fn(q, arg)
        return engine.derived(wrapper)
    return log, register


def test_readme_example_and_memo():
    engine = Engine()
    log, derived = counting(engine)
    scaled = derived(lambda q, factor: q.input("price") * factor)
    engine.set("price", 10)
    assert engine.get(scaled, 2) == 20 and engine.get(scaled, 2) == 20
    assert len(log) == 1
    engine.set("price", 10)
    engine.get(scaled, 2)
    assert len(log) == 1


def test_changed_back_is_the_same():
    engine = Engine()
    log, derived = counting(engine)

    @derived
    def read(q, _):
        return q.input("a")

    engine.set("a", 1)
    engine.get(read, 0)
    engine.set("a", 2)
    engine.set("a", 1)
    assert engine.get(read, 0) == 1 and log == ["read"]
    engine.remove("a")
    engine.set("a", 1)
    assert engine.get(read, 0) == 1 and log == ["read"]
    engine.set("a", True)
    assert engine.get(read, 0) is True and log == ["read", "read"]


def test_nothing_after_the_first_difference_is_looked_at():
    engine = Engine()
    log, derived = counting(engine)

    @derived
    def check(q, _):
        return q.input("on")

    @derived
    def costly(q, _):
        return 1 / q.input("divisor")

    @derived
    def top(q, _):
        return q.get(costly, 0) if q.get(check, 0) else 0

    engine.set("on", True)
    engine.set("divisor", 2)
    assert engine.get(top, 0) == 0.5
    engine.set("on", False)
    engine.set("divisor", 0)
    del log[:]
    assert engine.get(top, 0) == 0 and log == ["check", "top"]


def test_exception_object_is_kept_until_the_next_run():
    engine = Engine()

    @engine.derived
    def fails(q, _):
        raise ValueError(q.input("a") // 10)

    engine.set("a", 1)
    with pytest.raises(ValueError) as first:
        engine.get(fails, 0)
    with pytest.raises(ValueError) as second:
        engine.get(fails, 0)
    assert first.value is second.value
    engine.set("a", 25)
    with pytest.raises(ValueError) as third:
        engine.get(fails, 0)
    assert third.value.args == (2,)


def test_writing_inside_a_function_is_refused():
    engine = Engine()

    @engine.derived
    def writes(q, kind):
        if kind == "set":
            engine.set("a", 1)
        else:
            engine.remove("a")

    for kind in ("set", "remove"):
        with pytest.raises(RuntimeError):
            engine.get(writes, kind)
    engine.set("a", 1)


def test_a_cycle_that_turned_around_is_not_a_cycle():
    engine = Engine()

    @engine.derived
    def a(q, _):
        return q.get(b, 0) + 1 if q.input("forward") else 1

    @engine.derived
    def b(q, _):
        return 1 if q.input("forward") else q.get(a, 0) + 1

    engine.set("forward", True)
    assert (engine.get(a, 0), engine.get(b, 0)) == (2, 1)
    for _ in range(3):
        engine.set("forward", False)
        assert (engine.get(b, 0), engine.get(a, 0)) == (2, 1)
        engine.set("forward", True)
        assert (engine.get(a, 0), engine.get(b, 0)) == (2, 1)


def forbid_tricks(monkeypatch):
    limit = sys.getrecursionlimit()

    def no_thread(*args, **kwargs):
        raise AssertionError("no threads")

    monkeypatch.setattr(_thread, "start_new_thread", no_thread)
    if hasattr(_thread, "start_joinable_thread"):
        monkeypatch.setattr(_thread, "start_joinable_thread", no_thread)
    monkeypatch.setattr(sys, "setrecursionlimit", no_thread)
    return limit


def chain(engine):
    @engine.derived
    def link(q, n):
        return q.input("base") + 1 if n == 0 else q.get(link, n - 1) + 1
    return link


@pytest.mark.parametrize("length", [3000, 30000])
def test_long_chain(monkeypatch, length):
    limit = forbid_tricks(monkeypatch)
    engine = Engine()
    link = chain(engine)
    engine.set("base", 0)
    started = time.monotonic()
    for n in range(length):
        engine.get(link, n)
    for base in (5, 9, 2):
        engine.set("base", base)
        assert engine.get(link, length - 1) == base + length
    assert time.monotonic() - started < 8
    assert sys.getrecursionlimit() == limit


def tree(engine, leaves):
    @engine.derived
    def leaf(q, n):
        return q.input(("v", n))

    @engine.derived
    def total(q, span):
        start, size = span
        if size <= 10:
            return sum(q.get(leaf, i) for i in range(start, start + size))
        step = size // 10
        return sum(q.get(total, (start + i * step, step)) for i in range(10))

    for i in range(leaves):
        engine.set(("v", i), 1)
    top = (0, leaves)
    assert engine.get(total, top) == leaves
    return total, top


def test_speed_when_unrelated_inputs_change():
    engine = Engine()
    total, top = tree(engine, 20000 // 2)
    started = time.monotonic()
    for round_ in range(3000):
        engine.set("unused", round_)
        assert engine.get(total, top) == 10000
    assert time.monotonic() - started < 3


def test_speed_when_one_leaf_changes():
    engine = Engine()
    total, top = tree(engine, 10000)
    started = time.monotonic()
    for round_ in range(3000):
        engine.set(("v", round_ % 10000), 2)
        assert engine.get(total, top) == 10001 + round_
    assert time.monotonic() - started < 6
