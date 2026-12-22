from sheet import Sheet


def test_add():
    s = Sheet()
    s.set("A1", "2")
    s.set("A2", "=A1*3")
    assert s.get("A2") == 6.0
