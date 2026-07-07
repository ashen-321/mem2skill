#!/usr/bin/env python3
"""Generate the pilot A/B task fixtures (deterministic, self-contained, no PII).

10 tasks stratified over the intents of the surviving skill library:
  T01-T05  test-failure repair   (pytest suite fails on a seeded code bug)
  T06-T08  import-error repair   (package fails to import)
  T09-T10  dependency install    (venv + install + verify)

Each task dir contains: repo/ (the fixture), prompt.txt, check.sh.
Usage: python make_tasks.py <out_dir>
"""

from __future__ import annotations

import os
import stat
import sys
import textwrap
from pathlib import Path

PROMPT_FIX = (
    "The test suite in this repository is failing. Find the bug in the source "
    "code and fix it so that all tests pass. Do not modify the tests. "
    "Run the tests to confirm before finishing."
)
PROMPT_IMPORT = (
    "This Python package fails to import. Diagnose the import error and fix it "
    "so that `python -c \"import {pkg}\"` succeeds and the tests pass. "
    "Do not modify the tests. Run the tests to confirm before finishing."
)
PROMPT_DEPS = (
    "Set up this project so its test suite runs: create a virtual environment "
    "at ./venv, install the dependencies from requirements.txt into it, and run "
    "the tests with ./venv/bin/python -m pytest to confirm they pass."
)

CHECK_PYTEST = "#!/bin/sh\ncd \"$(dirname \"$0\")/repo\" && python3 -m pytest -q >/dev/null 2>&1\n"
CHECK_VENV = ("#!/bin/sh\ncd \"$(dirname \"$0\")/repo\" && "
              "./venv/bin/python -m pytest -q >/dev/null 2>&1\n")


def w(base: Path, rel: str, content: str) -> None:
    p = base / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(content))


def make_task(root: Path, name: str, prompt: str, check: str,
              files: dict[str, str]) -> None:
    t = root / name
    for rel, content in files.items():
        w(t, f"repo/{rel}", content)
    w(t, "prompt.txt", prompt)
    w(t, "check.sh", check)
    os.chmod(t / "check.sh", os.stat(t / "check.sh").st_mode | stat.S_IEXEC)


def main() -> None:
    root = Path(sys.argv[1])

    # ---- T01-T05: test-failure repair --------------------------------------
    make_task(root, "T01_offbyone", PROMPT_FIX, CHECK_PYTEST, {
        "stats.py": """\
            def moving_sum(xs, k):
                \"\"\"Sum of each length-k window of xs.\"\"\"
                out = []
                for i in range(len(xs) - k):  # bug: misses the final window
                    out.append(sum(xs[i:i + k]))
                return out
            """,
        "test_stats.py": """\
            from stats import moving_sum

            def test_windows():
                assert moving_sum([1, 2, 3, 4], 2) == [3, 5, 7]

            def test_single_window():
                assert moving_sum([5, 5], 2) == [10]
            """,
    })

    make_task(root, "T02_wrongreturn", PROMPT_FIX, CHECK_PYTEST, {
        "prices.py": """\
            def apply_discount(price, pct):
                \"\"\"Return price reduced by pct percent, rounded to cents.\"\"\"
                discounted = price * pct / 100.0  # bug: returns the discount
                return round(discounted, 2)
            """,
        "test_prices.py": """\
            from prices import apply_discount

            def test_ten_percent():
                assert apply_discount(200.0, 10) == 180.0

            def test_zero_percent():
                assert apply_discount(99.99, 0) == 99.99
            """,
    })

    make_task(root, "T03_strformat", PROMPT_FIX, CHECK_PYTEST, {
        "slug.py": """\
            import re

            def slugify(title):
                \"\"\"Lowercase, spaces to dashes, strip other punctuation.\"\"\"
                title = title.lower()
                title = re.sub(r"[^a-z0-9 ]", "", title)
                return title.replace("  ", "-")  # bug: single spaces survive
            """,
        "test_slug.py": """\
            from slug import slugify

            def test_basic():
                assert slugify("Hello World") == "hello-world"

            def test_punct():
                assert slugify("A, B & C!") == "a-b-c"
            """,
    })

    make_task(root, "T04_edgecase", PROMPT_FIX, CHECK_PYTEST, {
        "median.py": """\
            def median(xs):
                xs = sorted(xs)
                n = len(xs)
                return xs[n // 2]  # bug: wrong for even-length lists
            """,
        "test_median.py": """\
            from median import median

            def test_odd():
                assert median([3, 1, 2]) == 2

            def test_even():
                assert median([4, 1, 3, 2]) == 2.5
            """,
    })

    make_task(root, "T05_comparison", PROMPT_FIX, CHECK_PYTEST, {
        "retry.py": """\
            def should_retry(status, attempt, max_attempts=3):
                \"\"\"Retry 5xx responses while attempts remain.\"\"\"
                return status >= 500 and attempt > max_attempts  # bug: inverted
            """,
        "test_retry.py": """\
            from retry import should_retry

            def test_retries_server_error():
                assert should_retry(503, 1) is True

            def test_stops_at_max():
                assert should_retry(503, 3) is False

            def test_no_retry_on_404():
                assert should_retry(404, 1) is False
            """,
    })

    # ---- T06-T08: import-error repair --------------------------------------
    make_task(root, "T06_misspelled_module", PROMPT_IMPORT.format(pkg="calclib"),
              CHECK_PYTEST, {
        "calclib/__init__.py": "from calclib.operations import add, sub\n",
        "calclib/operatons.py": """\
            def add(a, b):
                return a + b

            def sub(a, b):
                return a - b
            """,
        "test_calclib.py": """\
            from calclib import add, sub

            def test_add():
                assert add(2, 3) == 5

            def test_sub():
                assert sub(5, 3) == 2
            """,
    })

    make_task(root, "T07_missing_export", PROMPT_IMPORT.format(pkg="textkit"),
              CHECK_PYTEST, {
        "textkit/__init__.py": "from textkit.clean import strip_tags\n",
        "textkit/clean.py": """\
            import re

            def _strip_tags_impl(html):
                return re.sub(r"<[^>]+>", "", html)
            """,
        "test_textkit.py": """\
            from textkit import strip_tags

            def test_strip():
                assert strip_tags("<b>hi</b>") == "hi"
            """,
    })

    make_task(root, "T08_circular_import", PROMPT_IMPORT.format(pkg="orders"),
              CHECK_PYTEST, {
        "orders/__init__.py": "from orders.cart import Cart\n",
        "orders/cart.py": """\
            from orders.pricing import total  # circular: pricing imports cart

            class Cart:
                def __init__(self):
                    self.items = []

                def add(self, price):
                    self.items.append(price)

                def total(self):
                    return total(self.items)
            """,
        "orders/pricing.py": """\
            from orders.cart import Cart  # bug: unnecessary circular import

            def total(prices):
                return sum(prices)
            """,
        "test_orders.py": """\
            from orders import Cart

            def test_total():
                c = Cart()
                c.add(2.0)
                c.add(3.0)
                assert c.total() == 5.0
            """,
    })

    # ---- T09-T10: dependency install ----------------------------------------
    make_task(root, "T09_install_tabulate", PROMPT_DEPS, CHECK_VENV, {
        "requirements.txt": "tabulate>=0.9\npytest\n",
        "report.py": """\
            from tabulate import tabulate

            def render(rows):
                return tabulate(rows, headers=["name", "count"])
            """,
        "test_report.py": """\
            from report import render

            def test_render():
                out = render([["a", 1]])
                assert "name" in out and "a" in out
            """,
    })

    make_task(root, "T10_install_six", PROMPT_DEPS, CHECK_VENV, {
        "requirements.txt": "six>=1.16\npytest\n",
        "compat.py": """\
            import six

            def text(value):
                return six.text_type(value)
            """,
        "test_compat.py": """\
            from compat import text

            def test_text():
                assert text(5) == "5"
            """,
    })

    print(f"Wrote 10 task fixtures under {root}")


if __name__ == "__main__":
    main()
