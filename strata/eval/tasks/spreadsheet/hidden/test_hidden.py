import pytest
from sheet import Sheet


def sheet(**cells):
    s = Sheet()
    for name, content in cells.items():
        s.set(name, content)
    return s


def test_types_and_names():
    s = sheet(A1="-2.5", A2="hi", A3="=1")
    assert (s.get("A1"), s.get("A2"), s.get("A3"), s.get("B1")) == (-2.5, "hi", 1.0, None)
    for bad in ("a1", "A0", "A100", "AA1"):
        with pytest.raises(ValueError):
            s.set(bad, "1")


def test_arithmetic():
    s = sheet(A1="4", B1="= -(A1 - 1) * 2 / 4 + C9")
    assert s.get("B1") == -1.5


def test_functions_and_ranges():
    s = sheet(A1="1", B2="5", A2="text", C1="=SUM(B2:A1)", C2="=COUNT(A1:B2, 7)",
              C3="=AVG(A1:B2)", C4="=MIN(D1:D3)", C5="=SUM(D1)", C6="=MAX(A2, A1*10)")
    assert [s.get(f"C{i}") for i in range(1, 7)] == [6.0, 3.0, 3.0, "#DIV/0!", 0.0, 10.0]


def test_errors():
    s = sheet(A1="x", B1="=A1+1", B2="=1/0", B3="=NOPE(1)", B4="=1+", B5="=A1:A2",
              B6="=AA1", C1="=COUNT(B2)", C2="=B2+B3", C3="=SUM(B3:B4, B2)", C4="=B3+A1")
    assert [s.get(f"B{i}") for i in range(1, 7)] == ["#VALUE!", "#DIV/0!", "#PARSE!", "#PARSE!", "#PARSE!", "#PARSE!"]
    assert [s.get(f"C{i}") for i in range(1, 5)] == ["#DIV/0!", "#DIV/0!", "#PARSE!", "#PARSE!"]


def test_cycle_and_recovery():
    s = sheet(A1="=B1", B1="=A1+1", C1="=A1", D1="=SUM(D1:D2)")
    assert [s.get(c) for c in ("A1", "B1", "C1", "D1")] == ["#CYCLE!"] * 4
    s.set("B1", "2")
    assert [s.get(c) for c in ("A1", "B1", "C1")] == [2.0, 2.0, 2.0]


def test_callbacks():
    s = sheet(A1="1", A2="=A1*0", A10="=A1")
    seen = []
    s.on_change(seen.append)
    s.set("A1", "2")
    assert seen == [["A1", "A10"]]
    s.set("A1", "2")
    s.set("B1", "")
    assert len(seen) == 1
    s.set("A1", "")
    assert seen[-1] == ["A1", "A10"]


def test_long_chain():
    s = Sheet()
    names = [f"{chr(65 + i // 99)}{i % 99 + 1}" for i in range(2000)]
    for i in range(1999, 0, -1):
        s.set(names[i], f"={names[i - 1]}+1")
    s.set(names[0], "1")
    assert s.get(names[-1]) == 2000.0
