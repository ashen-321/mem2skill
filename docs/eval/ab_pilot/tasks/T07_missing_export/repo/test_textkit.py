from textkit import strip_tags

def test_strip():
    assert strip_tags("<b>hi</b>") == "hi"
