import copy

import pytest
from scheduler import Cycle, MissingDependency, levels, order, run

T = {"build": {"deps": ["fetch"]}, "fetch": {}, "lint": {"deps": ["fetch"], "priority": 5},
     "test": {"deps": ["build", "build"]}, "docs": {"priority": 1}, "ship": {"deps": ["test", "lint"]}}


def test_order_priority():
    assert order(T) == ["docs", "fetch", "lint", "build", "test", "ship"]


def test_levels():
    assert levels(T) == [["docs", "fetch"], ["lint", "build"], ["test"], ["ship"]]


def test_input_untouched():
    before = copy.deepcopy(T)
    order(T); levels(T); run(T, lambda n: None)
    assert T == before


def test_run_transitive_skip():
    def execute(name):
        if name == "build":
            raise ValueError
    assert run(T, execute) == {"done": ["docs", "fetch", "lint"], "failed": ["build"], "skipped": ["test", "ship"]}


def test_retries():
    calls = []

    def execute(name):
        calls.append(name)
        if name == "a" and calls.count("a") < 3:
            raise RuntimeError
        if name == "b":
            raise RuntimeError
    assert run({"a": {}, "b": {}}, execute, retries=2) == {"done": ["a"], "failed": ["b"], "skipped": []}
    assert calls == ["a", "a", "a", "b", "b", "b"]


def test_success_runs_once():
    calls = []
    run({"a": {}}, calls.append, retries=3)
    assert calls == ["a"]


@pytest.mark.parametrize("function", [order, levels, lambda t: run(t, lambda n: pytest.fail("ran"))])
def test_cycle(function):
    tasks = {"ok": {}, "z": {"deps": ["m"]}, "m": {"deps": ["c"]}, "c": {"deps": ["z"]}, "x": {"deps": ["z"]}}
    with pytest.raises(Cycle) as caught:
        function(tasks)
    assert caught.value.path == ["c", "z", "m"]


def test_self_cycle_and_missing_first():
    with pytest.raises(Cycle) as caught:
        order({"a": {"deps": ["a"]}})
    assert caught.value.path == ["a"]
    with pytest.raises(MissingDependency) as caught:
        order({"a": {"deps": ["a"]}, "b": {"deps": ["nope"]}})
    assert caught.value.name == "nope"
