import time

import pytest

from resolver import ResolutionError, resolve


def v(*versions, needs=()):
    return {version: list(needs) for version in versions}


def test_newest_and_only_needed():
    index = {"a": v("1.0.0", "1.10.0", "1.2.0", needs=["b>=1.0.0"]), "b": v("1.0.0", "2.0.0"), "c": v("1.0.0")}
    assert resolve(index, ["a"]) == {"a": "1.10.0", "b": "2.0.0"}
    assert resolve(index, []) == {}


@pytest.mark.parametrize("spec,expected", [
    ("a~1.2.0", "1.2.5"), ("a^1.2.0", "1.4.0"), ("a^0.2.0", "0.2.9"), ("a<=1.2.5,!=1.2.5", "1.2.0"),
    ("a>1.4.0", "2.0.0"), ("a<1.0.0", "0.3.0"), ("a>=1.0.0,<1.4.0", "1.2.5"),
])
def test_clauses(spec, expected):
    index = {"a": v("0.2.0", "0.2.9", "0.3.0", "1.2.0", "1.2.5", "1.4.0", "2.0.0")}
    assert resolve(index, [spec]) == {"a": expected}


@pytest.mark.parametrize("bad", ["a>=1.0", "a=1.0.0", "a >=1.0.0", "a>=1.0.0,", ">=1.0.0"])
def test_malformed(bad):
    with pytest.raises(ValueError):
        resolve({"a": v("1.0.0")}, [bad])


def test_prereleases():
    index = {"a": v("1.0.0", "1.1.0-rc.2", "1.1.0-rc.10"), "b": v("1.0.0", needs=["a==1.1.0-rc.2"])}
    assert resolve(index, ["a"]) == {"a": "1.0.0"}
    assert resolve(index, ["a>=1.0.1", "a==1.1.0-rc.10"]) == {"a": "1.1.0-rc.10"}
    assert resolve(index, ["a==1.1.0-rc.2", "b"]) == {"a": "1.1.0-rc.2", "b": "1.0.0"}
    for requirements in (["a", "b"], ["a>1.0.0"]):
        with pytest.raises(ResolutionError):
            resolve(index, requirements)


def test_backtracking_and_priority():
    index = {"a": {"2.0.0": ["c<2.0.0"], "1.0.0": ["c"]}, "b": {"2.0.0": ["c>=2.0.0"], "1.0.0": ["c"]}, "c": v("1.0.0", "2.0.0")}
    assert resolve(index, ["a", "b"]) == {"a": "2.0.0", "b": "1.0.0", "c": "1.0.0"}
    assert resolve(index, ["b", "a"]) == {"a": "1.0.0", "b": "2.0.0", "c": "2.0.0"}


def test_dependency_leaves_when_parent_changes():
    index = {"a": {"2.0.0": ["x", "c>=2.0.0"], "1.0.0": []}, "x": v("1.0.0"), "c": v("1.0.0")}
    assert resolve(index, ["a"]) == {"a": "1.0.0"}


def test_cycle_and_unknown():
    index = {"a": v("1.0.0", needs=["b"]), "b": v("1.0.0", needs=["a>=1.0.0"])}
    assert resolve(index, ["a"]) == {"a": "1.0.0", "b": "1.0.0"}
    for requirement in ["nope", "a>=2.0.0"]:
        with pytest.raises(ResolutionError):
            resolve(index, [requirement])
    with pytest.raises(ResolutionError):
        resolve({"a": v("1.0.0", needs=["ghost"])}, ["a"])


def wide():
    many = [f"{n}.0.0" for n in range(1, 21)]
    index = {f"p{i:02d}": v(*many) for i in range(40)}
    index["q"] = v("1.0.0", "2.0.0")
    index["z"] = v(*many[:3], needs=["q==2.0.0"])
    index["p39"] = v(*many, needs=["z"])
    return index, [f"p{i:02d}" for i in range(40)]


def test_fast_failure():
    index, wanted = wide()
    started = time.monotonic()
    with pytest.raises(ResolutionError):
        resolve(index, wanted + ["q<2.0.0"])
    assert time.monotonic() - started < 8


def test_fast_solution_after_conflict():
    index, wanted = wide()
    index["p39"]["1.0.0"] = []
    started = time.monotonic()
    result = resolve(index, wanted + ["q<2.0.0"])
    assert time.monotonic() - started < 8
    assert result == {**{f"p{i:02d}": "20.0.0" for i in range(39)}, "p39": "1.0.0", "q": "1.0.0"}
