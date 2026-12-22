from cache import Cache


def test_set_get():
    c = Cache(2, lambda: 0)
    c.set("a", 1)
    assert c.get("a") == 1
    assert c.get("b", 5) == 5
