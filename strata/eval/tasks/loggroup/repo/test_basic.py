from loggroup import summarise


def test_count():
    assert summarise(["2027-01-01T10:00:00Z INFO hi\n"])["levels"] == {"INFO": 1}
