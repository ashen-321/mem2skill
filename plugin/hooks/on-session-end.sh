#!/usr/bin/env bash
# Auto-extract session data after Claude Code responds.
# Throttled: skips if last extraction was < 60s ago.
set -euo pipefail

LOCK_DIR="${HOME}/.claude/mem2skills"
STAMP_FILE="${LOCK_DIR}/last_extract"
LOG_FILE="${LOCK_DIR}/logs/hook.log"
COOLDOWN=60  # seconds

# Guard: m2s must be installed
if ! command -v m2s &>/dev/null; then
    exit 0
fi

# Guard: database must exist
DB="${LOCK_DIR}/mem2skills.db"
if [ ! -f "$DB" ]; then
    exit 0
fi

# Throttle: skip if last run was recent
mkdir -p "${LOCK_DIR}/logs"
if [ -f "$STAMP_FILE" ]; then
    last=$(cat "$STAMP_FILE")
    now=$(date +%s)
    if (( now - last < COOLDOWN )); then
        exit 0
    fi
fi

# Record timestamp and run in background
date +%s > "$STAMP_FILE"
nohup m2s extract >> "$LOG_FILE" 2>&1 &
