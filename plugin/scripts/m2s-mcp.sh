#!/usr/bin/env bash
# Launch the mem2skills MCP server against this checkout when possible.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
PLUGIN_ROOT="$(cd -- "${SCRIPT_DIR}/.." >/dev/null 2>&1 && pwd)"

if [ -n "${MEM2SKILLS_REPO:-}" ]; then
  REPO_ROOT="${MEM2SKILLS_REPO}"
elif [ -d "${PLUGIN_ROOT}/../src/mem2skills" ]; then
  REPO_ROOT="$(cd -- "${PLUGIN_ROOT}/.." >/dev/null 2>&1 && pwd)"
elif [ -d "/opt/dlami/nvme/codes/agents/mem2skill/src/mem2skills" ]; then
  REPO_ROOT="/opt/dlami/nvme/codes/agents/mem2skill"
else
  REPO_ROOT=""
fi

if [ -n "${REPO_ROOT}" ]; then
  export PYTHONPATH="${REPO_ROOT}/src${PYTHONPATH:+:${PYTHONPATH}}"
fi

PYTHON_BIN="${PYTHON:-python}"
exec "${PYTHON_BIN}" -m mem2skills.mcp_server
