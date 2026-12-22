from decimal import Decimal


def _cents(text):
    value = Decimal(str(text)) * 100
    if value != int(value):
        raise ValueError("decimals")
    return int(value)


def _text(cents):
    sign = "-" if cents < 0 else ""
    return f"{sign}{abs(cents) // 100}.{abs(cents) % 100:02d}"


class Ledger:
    def __init__(self):
        self.total = {}

    def add(self, payer, amount, split):
        cents = _cents(amount)
        if cents <= 0 or not split:
            raise ValueError("amount or split")
        if isinstance(split, dict):
            percents = {n: Decimal(str(p)) for n, p in split.items()}
            if any(p < 0 for p in percents.values()) or sum(percents.values()) != 100:
                raise ValueError("percent")
            exact = {n: cents * p / 100 for n, p in percents.items()}
            shares = {n: int(v) for n, v in exact.items()}
            order = sorted(shares, key=lambda n: (-(exact[n] - shares[n]), n))
        else:
            if len(set(split)) != len(split):
                raise ValueError("duplicate")
            shares = {n: cents // len(split) for n in split}
            order = sorted(split)
        for name in order[: cents - sum(shares.values())]:
            shares[name] += 1
        self.total[payer] = self.total.get(payer, 0) + cents
        for name, share in shares.items():
            self.total[name] = self.total.get(name, 0) - share

    def balances(self):
        return {n: _text(v) for n, v in self.total.items()}

    def settle(self):
        left, out = dict(self.total), []
        while any(left.values()):
            debtor = min(left, key=lambda n: (left[n], n))
            creditor = min(left, key=lambda n: (-left[n], n))
            pay = min(-left[debtor], left[creditor])
            out.append((debtor, creditor, _text(pay)))
            left[debtor] += pay
            left[creditor] -= pay
        return out
