class Cart:
    def __init__(self, customer: str, lines: dict[int, int] | None = None):
        self.customer = customer
        self.lines = dict(lines or {})

    def add(self, product_id: int, quantity: int = 1) -> None:
        if quantity < 1:
            raise ValueError("quantity must be positive")
        self.lines[product_id] = self.lines.get(product_id, 0) + quantity

    def subtotal(self, inventory) -> int:
        return sum(inventory.price(pid) * qty for pid, qty in self.lines.items())
