#!/bin/sh
cd "$(dirname "$0")/repo" && python3 -m pytest -q >/dev/null 2>&1
