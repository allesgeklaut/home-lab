from conf import load


def test_basic(tmp_path):
    (tmp_path / "a.ini").write_text("[s]\nx = 1\n")
    assert load(tmp_path / "a.ini") == {"s": {"x": "1"}}
