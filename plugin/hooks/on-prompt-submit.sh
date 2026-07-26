#!/usr/bin/env bash
# Inject relevant skills into the prompt context. Best-effort; must never block.
set -uo pipefail

LOCK_DIR="${HOME}/.claude/mem2skills"

command -v m2s >/dev/null 2>&1 || exit 0
[ -f "${LOCK_DIR}/mem2skills.db" ] || exit 0

RAW="$(cat)"                          # UserPromptSubmit delivers a JSON envelope on stdin
[ -n "${RAW}" ] || exit 0

# Extract transcript_path (line 1) and prompt (lines 2+) from the envelope; fall
# back to the raw input if it is not JSON (or python3 is unavailable). The prompt
# goes last because it is the only field that may contain newlines.
ENVELOPE="$(printf '%s' "${RAW}" | python3 -c '
import json, sys
try:
    data = json.load(sys.stdin)
except Exception:
    sys.exit(0)
if not isinstance(data, dict):
    sys.exit(0)
transcript = data.get("transcript_path", "")
prompt = data.get("prompt", "")
sys.stdout.write((transcript if isinstance(transcript, str) else "").replace("\n", " "))
sys.stdout.write("\n")
sys.stdout.write(prompt if isinstance(prompt, str) else "")
' 2>/dev/null || true)"

TRANSCRIPT="$(printf '%s\n' "${ENVELOPE}" | sed -n 1p)"
PROMPT="$(printf '%s\n' "${ENVELOPE}" | tail -n +2)"
[ -n "${PROMPT}" ] || PROMPT="${RAW}"

# Session identity for impression logging. session_key matches how the extractor
# derives sessions.session_id (transcript stem) and project_name (parent dir).
IDENT=()
if [ -n "${TRANSCRIPT}" ]; then
  IDENT+=(--session-key "$(basename "${TRANSCRIPT}" .jsonl)")
  IDENT+=(--project "$(basename "$(dirname "${TRANSCRIPT}")")")
fi

timeout 3 m2s recall "${PROMPT}" --k 5 --format text "${IDENT[@]+"${IDENT[@]}"}" 2>/dev/null || true
exit 0
