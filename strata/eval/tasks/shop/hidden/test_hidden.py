from datetime import datetime, timezone

import pytest

from shop import pricing, reports, storage
from shop.cart import Cart
from shop.inventory import Inventory, OutOfStock
from shop.orders import Orders


def setup():
    inventory = Inventory()
    inventory.add_product(1, "kettle", 2495, 3)
    inventory.add_product(2, "mug", 799, 10)
    return Orders(inventory)


def at(*args):
    return datetime(*args, tzinfo=timezone.utc)


def cart(*lines, customer="a"):
    basket = Cart(customer)
    for product_id, quantity in lines:
        basket.add(product_id, quantity)
    return basket


def test_report_uses_shop_day():
    orders = setup()
    orders.place(cart((2, 1)), now=at(2026, 6, 30, 22, 30))
    orders.place(cart((2, 1)), now=at(2026, 12, 31, 22, 59))
    orders.place(cart((2, 1)), now=at(2026, 12, 31, 23, 0))
    assert reports.revenue_by_day(orders) == {"2026-07-01": 799, "2026-12-31": 799, "2027-01-01": 799}


def test_cancel_once():
    orders = setup()
    order = orders.place(cart((1, 1)))
    orders.cancel(order)
    orders.cancel(order)
    assert orders.inventory.stock(1) == 3
    assert reports.revenue_by_day(orders) == {}


@pytest.mark.parametrize("subtotal,code,voucher,expected", [
    (1005, "HALF", 0, 502), (1025, "SPRING10", 100, 822), (2495, "STAFF25", 500, 1371),
    (401, "HALF", 500, 0),
])
def test_discounts(subtotal, code, voucher, expected):
    assert pricing.total(subtotal, code, voucher) == expected


def test_carts_are_separate():
    first = Cart("a")
    first.add(1, 2)
    assert Cart("b").lines == {}


def test_reload(tmp_path):
    orders = setup()
    order = orders.place(cart((1, 2)), now=at(2026, 5, 1, 10, 0))
    storage.save(tmp_path / "s.json", orders)
    loaded = storage.load(tmp_path / "s.json")
    assert loaded.inventory.stock(1) == 1
    loaded.place(cart((1, 1)))
    loaded.cancel(order)
    assert loaded.inventory.stock(1) == 2
    assert loaded.inventory.low_stock(2) == [1]


def test_failed_order_changes_nothing():
    orders = setup()
    with pytest.raises(OutOfStock):
        orders.place(cart((2, 2), (1, 4)))
    assert (orders.inventory.stock(1), orders.inventory.stock(2)) == (3, 10)
    assert orders.orders == []
