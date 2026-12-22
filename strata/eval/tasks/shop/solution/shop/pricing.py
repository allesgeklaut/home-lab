from . import money

CODES = {"SPRING10": 10, "STAFF25": 25, "HALF": 50}


def total(subtotal: int, code: str | None = None, voucher: int = 0) -> int:
    if code is not None:
        subtotal -= money.percent_of(subtotal, CODES[code])
    return max(subtotal - voucher, 0)
