import re

def _strip_tags_impl(html):
    return re.sub(r"<[^>]+>", "", html)
