#!/usr/bin/env python3
"""Table-membership sensitivity: leave-one-out perturbation of the gate's
curated command tables, measured on the frozen corpus.

The gate's numeric thresholds are inert given the quantized score tables; the
operative free parameters are the tables themselves. For every table entry
that actually occurs in the frozen corpus we measure how many gate decisions
flip when that single entry is removed (TRIVIAL_COMMANDS, HIGH_VALUE_COMMANDS,
LOW_VALUE_SUBCOMMANDS), and how many flip when an observed unknown command is
added to HIGH_VALUE_COMMANDS.

Decisions measured:
  (a) baseline command patterns admitted (g_cmd >= 0.5), and
  (b) Bash error rows admitted to recovery mining (g_cmd > 0).

Usage: python perturb_tables.py <frozen_db> <out_json>
"""

from __future__ import annotations

import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path
from statistics import median

import mem2skills.core.skill_value as sv


def observed_command_pattern_rows(db_path: Path) -> list[str]:
    """Normalized commands with session-frequency >= 2 (the ungated pattern set)."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    seen: set[tuple[str, str]] = set()
    freq: Counter[str] = Counter()
    for row in conn.execute(
        "SELECT session_id, input_params FROM tool_uses "
        "WHERE tool_name='Bash' AND input_params IS NOT NULL"
    ):
        try:
            cmd = json.loads(row["input_params"]).get("command", "").strip()
        except (json.JSONDecodeError, TypeError):
            continue
        if not cmd:
            continue
        norm = sv.normalize_command(cmd)
        if not norm:
            continue
        key = (norm, row["session_id"])
        if key not in seen:
            seen.add(key)
            freq[norm] += 1
    conn.close()
    return sorted(c for c, n in freq.items() if n >= 2)


def observed_error_commands(db_path: Path) -> list[str]:
    """Raw commands of Bash error rows (candidate recovery seeds)."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    out = []
    for row in conn.execute(
        """
        SELECT input_params FROM tool_uses
        WHERE tool_name='Bash' AND input_params IS NOT NULL AND (
          output LIKE '%error%' OR output LIKE '%Error%' OR output LIKE '%ERROR%'
          OR output LIKE '%failed%' OR output LIKE '%Failed%')
        """
    ):
        try:
            cmd = json.loads(row["input_params"]).get("command", "").strip()
        except (json.JSONDecodeError, TypeError):
            continue
        if cmd:
            out.append(cmd)
    conn.close()
    return out


def decisions(pattern_cmds: list[str], error_cmds: list[str]) -> tuple[frozenset, int]:
    kept = frozenset(c for c in pattern_cmds
                     if sv.command_signal(c) >= sv.MIN_COMMAND_SIGNAL)
    admitted_errors = sum(1 for c in error_cmds if sv.command_signal(c) > 0.0)
    return kept, admitted_errors


def main() -> None:
    db_path = Path(sys.argv[1])
    out_path = Path(sys.argv[2])

    pattern_cmds = observed_command_pattern_rows(db_path)
    error_cmds = observed_error_commands(db_path)
    base_kept, base_err = decisions(pattern_cmds, error_cmds)

    heads = {c.split()[0] for c in pattern_cmds} | {
        sv.normalize_command(c).split()[0] for c in error_cmds if sv.normalize_command(c)}

    perturbations = []

    # (1) Remove one TRIVIAL command at a time (only entries observed in corpus).
    for entry in sorted(sv.TRIVIAL_COMMANDS & heads):
        sv.TRIVIAL_COMMANDS.discard(entry)
        kept, err = decisions(pattern_cmds, error_cmds)
        sv.TRIVIAL_COMMANDS.add(entry)
        perturbations.append({
            "table": "TRIVIAL_COMMANDS", "op": "remove", "entry": entry,
            "pattern_flips": len(kept ^ base_kept),
            "patterns_admitted": sorted(kept - base_kept),
            "error_rows_delta": err - base_err,
        })

    # (2) Remove one HIGH_VALUE command at a time (observed entries; tuples).
    observed_hv = {e for e in sv.HIGH_VALUE_COMMANDS if e[0] in heads}
    for entry in sorted(observed_hv):
        sv.HIGH_VALUE_COMMANDS.discard(entry)
        kept, err = decisions(pattern_cmds, error_cmds)
        sv.HIGH_VALUE_COMMANDS.add(entry)
        perturbations.append({
            "table": "HIGH_VALUE_COMMANDS", "op": "remove", "entry": " ".join(entry),
            "pattern_flips": len(kept ^ base_kept),
            "patterns_dropped": sorted(base_kept - kept),
            "error_rows_delta": err - base_err,
        })

    # (3) Remove one LOW_VALUE sub-command at a time (observed entries).
    observed_lv = {e for e in sv.LOW_VALUE_SUBCOMMANDS if e[0] in heads}
    for entry in sorted(observed_lv):
        sv.LOW_VALUE_SUBCOMMANDS.discard(entry)
        kept, err = decisions(pattern_cmds, error_cmds)
        sv.LOW_VALUE_SUBCOMMANDS.add(entry)
        perturbations.append({
            "table": "LOW_VALUE_SUBCOMMANDS", "op": "remove", "entry": " ".join(entry),
            "pattern_flips": len(kept ^ base_kept),
            "patterns_admitted": sorted(kept - base_kept),
            "error_rows_delta": err - base_err,
        })

    # (4) Promote each observed unrecognized pattern command into HIGH_VALUE.
    unknown = [c for c in pattern_cmds
               if 0.0 < sv.command_signal(c) < sv.MIN_COMMAND_SIGNAL]
    for entry in sorted(unknown):
        tup = tuple(entry.split())
        sv.HIGH_VALUE_COMMANDS.add(tup)
        kept, err = decisions(pattern_cmds, error_cmds)
        sv.HIGH_VALUE_COMMANDS.discard(tup)
        perturbations.append({
            "table": "HIGH_VALUE_COMMANDS", "op": "add", "entry": entry,
            "pattern_flips": len(kept ^ base_kept),
            "patterns_admitted": sorted(kept - base_kept),
            "error_rows_delta": err - base_err,
        })

    flips = [p["pattern_flips"] for p in perturbations]
    summary = {
        "n_pattern_rows": len(pattern_cmds),
        "n_error_rows": len(error_cmds),
        "baseline_kept_patterns": sorted(base_kept),
        "baseline_admitted_error_rows": base_err,
        "n_perturbations": len(perturbations),
        "pattern_flips_max": max(flips) if flips else 0,
        "pattern_flips_median": median(flips) if flips else 0,
        "pattern_flips_nonzero": sum(1 for f in flips if f),
        "by_table_max": {
            t: max((p["pattern_flips"] for p in perturbations if p["table"] == t and p["op"] == op),
                   default=0)
            for t, op in [("TRIVIAL_COMMANDS", "remove"), ("HIGH_VALUE_COMMANDS", "remove"),
                          ("LOW_VALUE_SUBCOMMANDS", "remove")]
        },
        "add_unknown_max_flips": max((p["pattern_flips"] for p in perturbations if p["op"] == "add"),
                                     default=0),
        "error_row_delta_max": max((abs(p["error_rows_delta"]) for p in perturbations), default=0),
    }
    out = {"summary": summary, "perturbations": perturbations}
    out_path.write_text(json.dumps(out, indent=2))
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
