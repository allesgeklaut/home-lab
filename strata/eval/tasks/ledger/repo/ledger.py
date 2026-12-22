class Ledger:
    def __init__(self):
        self.total = {}

    def add(self, payer, amount, split):
        amount = float(amount)
        if isinstance(split, dict):
            shares = {n: round(amount * float(p) / 100, 2) for n, p in split.items()}
        else:
            shares = {n: round(amount / len(split), 2) for n in split}
        self.total[payer] = self.total.get(payer, 0) + amount
        for name, share in shares.items():
            self.total[name] = self.total.get(name, 0) - share

    def balances(self):
        return {n: f"{v:.2f}" for n, v in self.total.items()}

    def settle(self):
        out = []
        debtors = [[n, -v] for n, v in self.total.items() if v < 0]
        creditors = [[n, v] for n, v in self.total.items() if v > 0]
        for debtor, owed in debtors:
            for creditor in creditors:
                pay = min(owed, creditor[1])
                if pay:
                    out.append((debtor, creditor[0], f"{pay:.2f}"))
                    owed -= pay
                    creditor[1] -= pay
        return out
