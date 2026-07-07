#!/bin/sh
cd "$(dirname "$0")/repo" && ./venv/bin/python -m pytest -q >/dev/null 2>&1
