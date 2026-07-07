from orders.pricing import total  # circular: pricing imports cart

class Cart:
    def __init__(self):
        self.items = []

    def add(self, price):
        self.items.append(price)

    def total(self):
        return total(self.items)
