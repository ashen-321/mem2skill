from report import render

def test_render():
    out = render([["a", 1]])
    assert "name" in out and "a" in out
