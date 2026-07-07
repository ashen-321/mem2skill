from orders import Cart

def test_total():
    c = Cart()
    c.add(2.0)
    c.add(3.0)
    assert c.total() == 5.0
