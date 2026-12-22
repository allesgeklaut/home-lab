class OutOfStock(Exception):
    pass


class Inventory:
    def __init__(self):
        self.products: dict[int, dict] = {}

    def add_product(self, product_id: int, name: str, price: int, stock: int) -> None:
        self.products[product_id] = {"name": name, "price": price, "stock": stock}

    def price(self, product_id: int) -> int:
        return self.products[product_id]["price"]

    def stock(self, product_id: int) -> int:
        return self.products[product_id]["stock"]

    def take(self, product_id: int, quantity: int) -> None:
        item = self.products.get(product_id)
        if item is None or item["stock"] < quantity:
            raise OutOfStock(product_id)
        item["stock"] -= quantity

    def give_back(self, product_id: int, quantity: int) -> None:
        self.products[product_id]["stock"] += quantity

    def low_stock(self, threshold: int) -> list[int]:
        return sorted(pid for pid, p in self.products.items() if p["stock"] <= threshold)
