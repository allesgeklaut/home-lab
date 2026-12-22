from scheduler import order


def test_chain():
    assert order({"b": {"deps": ["a"]}, "a": {}}) == ["a", "b"]
