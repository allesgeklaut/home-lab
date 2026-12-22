from ledger import Ledger


def test_even():
    book = Ledger()
    book.add("a", "10", ["a", "b"])
    assert book.balances() == {"a": "5.00", "b": "-5.00"}
