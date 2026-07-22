#!/usr/bin/env bash
# Launch the mem2skills MCP server from a source checkout or installed snapshot.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd -P)"
PLUGIN_ROOT="$(cd -- "${SCRIPT_DIR}/.." >/dev/null 2>&1 && pwd -P)"

if [ -n "${MEM2SKILLS_REPO:-}" ]; then
  REPO_ROOT="$(cd -- "${MEM2SKILLS_REPO}" >/dev/null 2>&1 && pwd -P)"
elif [ -d "${PLUGIN_ROOT}/runtime/src/mem2skills" ]; then
  REPO_ROOT="${PLUGIN_ROOT}/runtime"
elif [ -d "${PLUGIN_ROOT}/../src/mem2skills" ]; then
  REPO_ROOT="$(cd -- "${PLUGIN_ROOT}/.." >/dev/null 2>&1 && pwd -P)"
else
  REPO_ROOT=""
fi

if [ -n "${REPO_ROOT}" ]; then
  export PYTHONPATH="${REPO_ROOT}/src${PYTHONPATH:+:${PYTHONPATH}}"
  if [ -x "${REPO_ROOT}/.venv/bin/python" ] \
    && "${REPO_ROOT}/.venv/bin/python" -c "import fastmcp" >/dev/null 2>&1; then
    exec "${REPO_ROOT}/.venv/bin/python" -m mem2skills.mcp_server
  fi
  if command -v uv >/dev/null 2>&1; then
    exec uv run --project "${REPO_ROOT}" --extra mcp python -m mem2skills.mcp_server
  fi
fi

PYTHON_BIN="${PYTHON:-python3}"
exec "${PYTHON_BIN}" -m mem2skills.mcp_server
