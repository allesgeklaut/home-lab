import pytest
from calc import CalcError, evaluate


@pytest.mark.parametrize("text,want", [
    ("2^3^2", 512), ("-2^2", -4), ("2^-1", 0.5), ("(-2)^2", 4), ("2*-3", -6),
    ("--3", 3), ("+4 - -1", 5), ("10-4-3", 3), ("100/10/5", 2), ("7%3*2", 2),
    ("-7%3", 2), (".5+3.5", 4), ("2*3^2", 18), ("min(3,1,2)", 1), ("max(5)", 5),
    ("abs(-2^2)", 4), ("max(1, min(9, 4), 2) * 2", 8),
])
def test_values(text, want):
    assert evaluate(text) == pytest.approx(want)


def test_variables():
    env = {}
    assert evaluate("x = 4", env) == 4
    assert evaluate("y_1 = x^2 + 1", env) == 17 and env == {"x": 4, "y_1": 17}


@pytest.mark.parametrize("text,position", [
    ("1 + $", 4), ("1 +", 3), ("(1+2", 4), ("1+2)", 3), ("1 2", 2), ("", 0),
    ("4 / (2-2)", 2), ("5 % 0", 2), ("2 * foo", 4), ("1 + nope(2)", 4),
    ("abs(1,2)", 0), ("min()", 0), ("1 + 2 = 3", 6), ("max = 2", 0),
])
def test_errors(text, position):
    with pytest.raises(CalcError) as caught:
        evaluate(text)
    assert caught.value.position == position
