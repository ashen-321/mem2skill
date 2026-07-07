#!/bin/bash
# Pilot A/B task-utility study runner.
#
# For each task x arm x seed: copy the fixture repo to a fresh tmp dir, install
# the compiled skill library into project-level .claude/skills for arm A (none
# for arm B), invoke `claude -p` headless with a turn cap, then score with the
# task's check.sh. Emits one JSON line per run.
#
# Usage: run_ab.sh <tasks_dir> <skills_dir> <out_jsonl> [seeds]
set -u

TASKS_DIR=$1
SKILLS_DIR=$2          # directory of compiled skill dirs (arm A library)
OUT=$3
SEEDS=${4:-2}
MAX_TURNS=30

: > "$OUT"

for task in "$TASKS_DIR"/T*/; do
  tname=$(basename "$task")
  for arm in skills noskills; do
    for seed in $(seq 1 "$SEEDS"); do
      work=$(mktemp -d "/tmp/ab_${tname}_${arm}_${seed}_XXXX")
      cp -r "$task/repo/." "$work/"
      if [ "$arm" = "skills" ]; then
        mkdir -p "$work/.claude/skills"
        cp -r "$SKILLS_DIR"/. "$work/.claude/skills/"
      fi
      prompt=$(cat "$task/prompt.txt")
      start=$(date +%s.%N)
      result=$(cd "$work" && timeout 900 claude -p "$prompt" \
        --output-format json --max-turns $MAX_TURNS \
        --strict-mcp-config --dangerously-skip-permissions 2>/dev/null)
      rc=$?
      end=$(date +%s.%N)
      wall=$(echo "$end $start" | awk '{printf "%.1f", $1-$2}')

      # Score AFTER the agent run, against the mutated working copy.
      checkdir=$(mktemp -d)
      cp -r "$work" "$checkdir/repo_holder"
      mkdir -p "$checkdir/t"; mv "$checkdir/repo_holder" "$checkdir/t/repo"
      cp "$task/check.sh" "$checkdir/t/check.sh"; chmod +x "$checkdir/t/check.sh"
      if "$checkdir/t/check.sh"; then success=true; else success=false; fi

      turns=$(echo "$result" | python3 -c 'import json,sys
try: d=json.load(sys.stdin); print(d.get("num_turns",-1))
except Exception: print(-1)' 2>/dev/null)
      cost=$(echo "$result" | python3 -c 'import json,sys
try: d=json.load(sys.stdin); print(d.get("total_cost_usd",-1))
except Exception: print(-1)' 2>/dev/null)

      echo "{\"task\": \"$tname\", \"arm\": \"$arm\", \"seed\": $seed, \"success\": $success, \"num_turns\": $turns, \"wall_s\": $wall, \"cost_usd\": $cost, \"exit\": $rc}" >> "$OUT"
      echo "[$(date +%H:%M:%S)] $tname $arm seed$seed -> success=$success turns=$turns wall=${wall}s"
      rm -rf "$work" "$checkdir"
    done
  done
done
echo "Done. Results in $OUT"
