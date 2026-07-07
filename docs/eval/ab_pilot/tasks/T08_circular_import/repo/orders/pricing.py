from orders.cart import Cart  # bug: unnecessary circular import

def total(prices):
    return sum(prices)
