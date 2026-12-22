import json
from pathlib import Path

from .inventory import Inventory
from .orders import Orders


def save(path, orders: Orders) -> None:
    data = {"products": orders.inventory.products, "orders": orders.orders}
    Path(path).write_text(json.dumps(data))


def load(path) -> Orders:
    data = json.loads(Path(path).read_text())
    inventory = Inventory()
    inventory.products = data["products"]
    orders = Orders(inventory)
    orders.orders = data["orders"]
    return orders
