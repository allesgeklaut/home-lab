from cache import Cache


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


def make(n=3):
    clock = Clock()
    return Cache(n, clock), clock


def test_get_refreshes_order():
    c, _ = make(2)
    c.set("a", 1); c.set("b", 2); c.get("a"); c.set("c", 3)
    assert c.keys() == ["a", "c"]


def test_peek_keeps_order():
    c, _ = make(2)
    c.set("a", 1); c.set("b", 2); assert c.peek("a") == 1; c.set("c", 3)
    assert c.keys() == ["b", "c"]


def test_overwrite_does_not_evict():
    c, _ = make(2)
    c.set("a", 1); c.set("b", 2); c.set("a", 10)
    assert c.keys() == ["b", "a"] and c.get("a") == 10 and c.get("b") == 2


def test_expiry_boundary():
    c, clock = make()
    c.set("a", 1, ttl=5); clock.t = 4.999; assert c.get("a") == 1
    clock.t = 5; assert c.get("a", "x") == "x" and len(c) == 0


def test_expired_evicted_before_live():
    c, clock = make(2)
    c.set("a", 1); c.set("b", 2, ttl=1); clock.t = 2; c.set("c", 3)
    assert c.keys() == ["a", "c"]


def test_zero_ttl_removes():
    c, _ = make()
    c.set("a", 1); c.set("a", 2, ttl=0)
    assert c.get("a") is None and len(c) == 0
    c.set("b", 1, ttl=-3); assert c.keys() == []


def test_delete_expired_is_false():
    c, clock = make()
    c.set("a", 1, ttl=1); c.set("n", None); clock.t = 3
    assert c.delete("a") is False and c.delete("n") is True and c.delete("n") is False


def test_stored_none():
    c, _ = make()
    c.set("a", None)
    assert c.get("a", "d") is None
