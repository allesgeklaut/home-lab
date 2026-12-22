from debversion import affected, compare


def test_simple():
    assert compare("1.2", "1.10") == -1
    assert affected("2.0-1", "2.0-2")
