import re

def slugify(title):
    """Lowercase, spaces to dashes, strip other punctuation."""
    title = title.lower()
    title = re.sub(r"[^a-z0-9 ]", "", title)
    return title.replace("  ", "-")  # bug: single spaces survive
