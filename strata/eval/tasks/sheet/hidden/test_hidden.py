import random
import time

import pytest

from sheet import Sheet


def make(**cells):
    sheet = Sheet()
    for ref, content in cells.items():
        sheet.set(ref, content)
    return sheet


@pytest.mark.parametrize("formula,expected", [
    ("=1+2*3", 7), ("=-2^2", 4), ("=2^3^2", 64), ("=(1+2)*3", 9), ("=7/2", 3.5), ("=10-4-3", 3),
    ("= 1 < 2 ", 1), ("=1+1=2", 1), ("=3<>3", 0), ("=2^-1", 0.5), ("=- - 3", 3),
    ("=A1*B1", 12), ("=a1+Z99", 3), ("=Z99", 0), ("=1/0", "#DIV/0!"), ("=A1+C1", "#VALUE!"),
    ("=C1=1", "#VALUE!"), ("=1/0+C1", "#DIV/0!"), ("=C1+1/0", "#VALUE!"),
])
def test_arithmetic(formula, expected):
    sheet = make(A1="3", B1="4", C1="hello")
    sheet.set("D1", formula)
    assert sheet.get("D1") == pytest.approx(expected) if not isinstance(expected, str) else sheet.get("D1") == expected


@pytest.mark.parametrize("formula,expected", [
    ("=SUM(A1:B3)", 12), ("=sum(A1:A3, B1, 10)", 15), ("=COUNT(A1:C3)", 5), ("=AVERAGE(A1:A3)", 2),
    ("=MIN(A1:B3)", -1), ("=MAX(C1:C3)", 0), ("=AVERAGE(C1:C3)", "#DIV/0!"), ("=SUM(C1)", 0),
    ("=SUM(C1+1)", "#VALUE!"), ("=COUNT(1+1, A1, C1)", 2), ("=IF(A1>0, 5, 1/0)", 5),
    ("=IF(0, C1+1, B3)", 7), ("=IF(1/0, 1, 2)", "#DIV/0!"), ("=SUM(D1:D2)", "#DIV/0!"),
    ("=COUNT(D1:D2)", "#DIV/0!"), ("=MAX(SUM(A1:A3), MIN(A1:B3)*-1)", 6),
])
def test_functions(formula, expected):
    sheet = make(A1="1", A2="2", A3="3", B1="-1", B2="", B3="7", C1="x", C2="y", D1="1", D2="=1/0")
    sheet.set("E1", formula)
    assert sheet.get("E1") == expected


@pytest.mark.parametrize("formula", [
    "=", "=1+", "=(1", "=A1:B2", "=A1:B2+1", "=SUM()", "=IF(1,2)", "=IF(1,A1:A2,0)", "=NOPE(1)",
    "=1 2", "=SUM(B2:A1)", "=AA1", "=A0", "=SUM(A1:)", "=1++",
])
def test_syntax_errors_change_nothing(formula):
    sheet = make(A1="5", B1="=A1*2")
    with pytest.raises(ValueError):
        sheet.set("B1", formula)
    assert sheet.raw("B1") == "=A1*2" and sheet.get("B1") == 10


def test_values_and_clearing():
    sheet = make(A1="12", A2="-3.5", A3="12a", A4="=A1+A2")
    assert [sheet.get(f"A{i}") for i in range(1, 6)] == [12, -3.5, "12a", 8.5, None]
    sheet.set("A1", "")
    assert (sheet.get("A1"), sheet.raw("A1"), sheet.get("A4")) == (None, "", -3.5)


def test_updates_follow_ranges():
    sheet = make(B1="=SUM(A1:A3)", C1="=B1*2")
    for ref, content, total in [("A2", "4", 4), ("A3", "=A2+1", 9), ("A2", "1", 3), ("A2", "", 1)]:
        sheet.set(ref, content)
        assert (sheet.get("B1"), sheet.get("C1")) == (total, total * 2)


def test_cycles():
    sheet = make(A1="=B1+1", B1="=C1+1", C1="1", D1="=A1*2", E1="=IF(1, 5, A1)")
    assert sheet.get("D1") == 6
    sheet.set("C1", "=A1")
    assert [sheet.get(r) for r in ("A1", "B1", "C1", "D1", "E1")] == ["#CYCLE!"] * 4 + [5]
    sheet.set("B1", "7")
    assert [sheet.get(r) for r in ("A1", "B1", "C1", "D1")] == [8, 7, 8, 16]


def test_cycle_through_the_branch_not_taken():
    sheet = make(A1="=IF(1, 2, B1)", B1="=A1")
    assert (sheet.get("A1"), sheet.get("B1")) == ("#CYCLE!", "#CYCLE!")
    sheet.set("C1", "=SUM(C1:C2)")
    assert sheet.get("C1") == "#CYCLE!"


def test_insert_row():
    sheet = make(A1="1", A2="2", A3="3", B1="=sum( a1:a3 )", B2="=A3*10", B5="=A1 + a2")
    sheet.insert_row(2)
    assert (sheet.raw("B1"), sheet.raw("B3"), sheet.raw("B6")) == ("=sum( A1:A4 )", "=A4*10", "=A1 + A3")
    assert sheet.raw("B2") == "" and sheet.raw("A2") == ""
    sheet.set("A2", "100")
    assert (sheet.get("B1"), sheet.get("B3"), sheet.get("B6")) == (106, 30, 3)


def test_insert_at_the_edges_of_a_range():
    sheet = make(C1="=SUM(A2:A4)")
    sheet.insert_row(5)
    assert sheet.raw("C1") == "=SUM(A2:A4)"
    sheet.insert_row(4)
    assert sheet.raw("C1") == "=SUM(A2:A5)"
    sheet.insert_row(2)
    assert sheet.raw("C1") == "=SUM(A3:A6)"


def test_delete_row():
    sheet = make(A1="1", A2="2", A3="3", B1="=SUM(A1:A3)", B3="=A2+A3", B4="=SUM(A2:B2)", B5="=A3")
    sheet.delete_row(2)
    assert (sheet.raw("B1"), sheet.get("B1")) == ("=SUM(A1:A2)", 4)
    assert (sheet.raw("B2"), sheet.get("B2")) == ("=#REF!+A2", "#REF!")
    assert (sheet.raw("B3"), sheet.get("B3")) == ("=SUM(#REF!)", "#REF!")
    assert (sheet.raw("B4"), sheet.get("B4")) == ("=A2", 3)
    sheet.set("C1", "=#REF!*2")
    assert sheet.get("C1") == "#REF!"


def test_delete_the_ends_of_a_range():
    sheet = make(C9="=SUM(A2:A4)")
    sheet.delete_row(2)
    assert sheet.raw("C8") == "=SUM(A2:A3)"
    sheet.delete_row(3)
    assert sheet.raw("C7") == "=SUM(A2:A2)"
    sheet.delete_row(1)
    assert sheet.raw("C6") == "=SUM(A1:A1)"


def random_content(rng):
    ref = lambda: rng.choice("ABC") + str(rng.randrange(1, 6))
    column, row = rng.choice("ABC"), rng.randrange(1, 4)
    return rng.choice([
        "", "2", "-1", "word", f"={ref()}+{ref()}", f"={ref()}/{ref()}", f"=SUM({column}{row}:C{row + 2})",
        f"=IF({ref()}>0, {ref()}, {ref()})", f"=COUNT({ref()}, {column}{row}:{column}{row + 1})", f"={ref()}",
    ])


@pytest.mark.parametrize("seed", range(10))
def test_incremental_matches_a_fresh_sheet(seed):
    rng = random.Random(seed)
    sheet, refs = Sheet(), [c + str(r) for c in "ABC" for r in range(1, 9)]
    for step in range(150):
        if step % 40 == 39:
            (sheet.insert_row if rng.random() < 0.5 else sheet.delete_row)(rng.randrange(1, 6))
        else:
            sheet.set(rng.choice(refs[:15]), random_content(rng))
        fresh = make(**{r: sheet.raw(r) for r in refs if sheet.raw(r)})
        assert {r: sheet.get(r) for r in refs} == {r: fresh.get(r) for r in refs}


def test_long_chain():
    sheet = Sheet()
    start = time.time()
    for i in range(2, 30001):
        sheet.set(f"A{i}", f"=A{i - 1}+1")
    sheet.set("A1", "5")
    assert sheet.get("A30000") == 30004
    sheet.set("A1", "=A30000")
    assert sheet.get("A15000") == "#CYCLE!"
    assert time.time() - start < 25


def test_many_small_changes():
    sheet = Sheet()
    for i in range(1, 20001):
        sheet.set(f"A{i}", "1")
        sheet.set(f"B{i}", f"=A{i}*2")
    start = time.time()
    for i in range(1, 3001):
        sheet.set(f"A{i}", str(i))
        assert sheet.get(f"B{i}") == 2 * i
    assert time.time() - start < 10
