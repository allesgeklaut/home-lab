from regex import search


def test_literal():
    assert search("b+", "abbbc") == (1, 4, ())
