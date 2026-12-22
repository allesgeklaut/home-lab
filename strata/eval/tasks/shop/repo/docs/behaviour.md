# Behaviour

* Money is in integer cents everywhere.
* A cart belongs to one customer. Adding a product again adds up the quantity.
* Discounts: first the percentage code, rounded half up to a whole cent, then the fixed
  voucher. The total never drops below zero.
* Placing an order is all or nothing: if any line cannot be served, no stock changes.
* Cancelling returns the stock once. Cancelling a cancelled order does nothing.
* Order times are stored in UTC. Reports group by the calendar day in the shop's time
  zone, Europe/Vienna. Cancelled orders do not count as revenue.
* Saving and loading keeps products (integer ids), stock and orders unchanged.
* "Low stock" means stock at or below the threshold.
