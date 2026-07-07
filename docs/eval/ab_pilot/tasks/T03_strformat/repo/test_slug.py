from slug import slugify

def test_basic():
    assert slugify("Hello World") == "hello-world"

def test_punct():
    assert slugify("A, B & C!") == "a-b-c"
