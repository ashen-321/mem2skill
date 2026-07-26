#!/usr/bin/env bash
# Auto-extract session data after Claude Code responds.
# Throttled: skips if last extraction was < 60s ago.
set -uo pipefail

LOCK_DIR="${HOME}/.claude/mem2skills"
STAMP_FILE="${LOCK_DIR}/last_extract"
LOG_DIR="${LOCK_DIR}/logs"
LOG_FILE="${LOG_DIR}/hook.log"
RUN_LOCK="${LOCK_DIR}/extract.lock"
COOLDOWN=60  # seconds

# Stop hooks are best-effort and must never block Claude from finishing.
if ! M2S_BIN="$(command -v m2s 2>/dev/null)"; then
    exit 0
fi

DB="${LOCK_DIR}/mem2skills.db"
if [ ! -f "$DB" ]; then
    exit 0
fi

if ! mkdir -p "$LOG_DIR" 2>/dev/null; then
    exit 0
fi

# Serialize duplicate global/plugin hooks and keep the lock while extraction runs.
if command -v flock >/dev/null 2>&1; then
    if ! { exec 9>"$RUN_LOCK"; } 2>/dev/null; then
        exit 0
    fi
    if ! flock -n 9; then
        exit 0
    fi
fi

if [ -f "$STAMP_FILE" ]; then
    last=$(cat "$STAMP_FILE" 2>/dev/null || true)
    now=$(date +%s)
    if [[ "$last" =~ ^[0-9]+$ ]] && (( now - last < COOLDOWN )); then
        exit 0
    fi
fi

if ! date +%s > "$STAMP_FILE" 2>/dev/null; then
    exit 0
fi

# One backgrounded subshell so learn runs *after* extract has written the session
# rows its attribution reads, still under this hook's lock. `m2s learn` no-ops when
# learning.enabled is false.
nohup sh -c '"$0" extract && "$0" learn' "$M2S_BIN" </dev/null >> "$LOG_FILE" 2>&1 &
exit 0
