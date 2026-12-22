import pytest
from ledger import Ledger


def test_leftover_alphabetical():
    book = Ledger()
    book.add("zed", "1.00", ["c", "a", "b"])
    assert book.balances() == {"zed": "1.00", "a": "-0.34", "b": "-0.33", "c": "-0.33"}


def test_percent_largest_fraction():
    book = Ledger()
    book.add("p", "0.10", {"a": "33.3", "b": "33.3", "c": "33.4"})
    assert book.balances() == {"p": "0.10", "a": "-0.03", "b": "-0.03", "c": "-0.04"}
    book = Ledger()
    book.add("p", "0.01", {"b": 50, "a": 50})
    assert book.balances() == {"p": "0.01", "a": "-0.01", "b": "0.00"}


def test_no_float_drift():
    book = Ledger()
    for _ in range(100):
        book.add("a", "0.10", ["b"])
    book.add("b", "10", ["a"])
    assert book.balances() == {"a": "0.00", "b": "0.00"} and book.settle() == []


def test_large_amount_exact():
    book = Ledger()
    book.add("a", "90071992547409.93", ["b"])
    assert book.balances()["b"] == "-90071992547409.93"


def test_settle_order():
    book = Ledger()
    book.add("a", "50", ["c"])
    book.add("b", "30", ["d"])
    book.add("a", "10", ["d"])
    assert book.settle() == [("c", "a", "50.00"), ("d", "b", "30.00"), ("d", "a", "10.00")]


def test_settle_recomputes_largest():
    book = Ledger()
    book.add("x", "60", ["m"])
    book.add("y", "50", ["n"])
    book.add("x", "5", ["n"])
    assert book.settle() == [("m", "x", "60.00"), ("n", "y", "50.00"), ("n", "x", "5.00")]


@pytest.mark.parametrize("amount,split", [
    ("0", ["a"]), ("-1", ["a"]), ("1.001", ["a"]), ("1", []), ("1", ["a", "a"]),
    ("1", {"a": 50, "b": 49}), ("1", {"a": 150, "b": -50}), ("1", {}),
])
def test_invalid_changes_nothing(amount, split):
    book = Ledger()
    with pytest.raises(ValueError):
        book.add("p", amount, split)
    assert book.balances() == {}
