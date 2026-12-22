from datetime import datetime, timezone

from . import pricing
from .inventory import OutOfStock


class Orders:
    def __init__(self, inventory):
        self.inventory = inventory
        self.orders: list[dict] = []

    def place(self, cart, code=None, voucher=0, now: datetime | None = None) -> int:
        """Returns the new order's id. `now` is timezone-aware."""
        for product_id, quantity in cart.lines.items():
            if product_id not in self.inventory.products or self.inventory.stock(product_id) < quantity:
                raise OutOfStock(product_id)
        for product_id, quantity in cart.lines.items():
            self.inventory.take(product_id, quantity)
        now = now or datetime.now(timezone.utc)
        order = {
            "id": len(self.orders) + 1,
            "customer": cart.customer,
            "lines": dict(cart.lines),
            "total": pricing.total(cart.subtotal(self.inventory), code, voucher),
            "created": now.astimezone(timezone.utc).isoformat(),
            "cancelled": False,
        }
        self.orders.append(order)
        return order["id"]

    def get(self, order_id: int) -> dict:
        return self.orders[order_id - 1]

    def cancel(self, order_id: int) -> None:
        order = self.get(order_id)
        if order["cancelled"]:
            return
        for product_id, quantity in order["lines"].items():
            self.inventory.give_back(product_id, quantity)
        order["cancelled"] = True
