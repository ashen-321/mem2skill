#!/usr/bin/env python3
"""Regenerate the paper's Table 1 (baseline vs. gated mining) on a frozen corpus.

Baseline = the pipeline's own ungated configuration (min_frequency=2, no value
model). Reproduced by monkeypatching the value-gate functions that the analyzer
binds at import time, plus a faithful ungated re-implementation of the
file-association miner (whose cross-project/scratch gates are inline).

Gated = (a) default analyzer mining for source-gated families (command_pattern,
error_recovery source rows, file_association), and (b) the shared pattern-level
gate `pattern_is_low_value` applied to baseline rows for the pattern-gated
families (tool_sequence, error_recovery), mirroring the paper's methodology.

Usage: python mine_baseline_gated.py <frozen_db> <out_json>
"""

from __future__ import annotations

import json
import shlex
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

import mem2skills.core.analyzer as analyzer_mod
from mem2skills.core.analyzer import PatternAnalyzer
from mem2skills.core.skill_value import (
    command_signal,
    normalize_command,
    pattern_is_low_value,
)

MIN_FREQUENCY = 2
MIN_SCORE = 0.3  # config default (analysis.min_score); constructor default is 0.5


def counts_by_type(patterns) -> dict[str, int]:
    c: Counter[str] = Counter(p.pattern_type.value for p in patterns)
    return dict(sorted(c.items()))


def mine_baseline(db_path: Path):
    """Ungated mining: neutralize every gate the analyzer binds by name."""
    saved = {
        "command_signal": analyzer_mod.command_signal,
        "MIN_COMMAND_SIGNAL": analyzer_mod.MIN_COMMAND_SIGNAL,
        "is_scratch_file": analyzer_mod.is_scratch_file,
    }
    try:
        analyzer_mod.command_signal = lambda c: 1.0  # kills cmd gate + error source gate
        analyzer_mod.MIN_COMMAND_SIGNAL = 0.0
        analyzer_mod.is_scratch_file = lambda p: False
        pa = PatternAnalyzer(db_path, min_frequency=MIN_FREQUENCY,
                             min_score=MIN_SCORE, emit_file_associations=False)
        patterns = pa.analyze()
    finally:
        for k, v in saved.items():
            setattr(analyzer_mod, k, v)
    return patterns


def mine_baseline_file_assocs(db_path: Path) -> int:
    """File co-edit pairs >= MIN_FREQUENCY sessions, no cross-project/scratch gate.

    Mirrors PatternAnalyzer._build_file_association_patterns minus its two
    inline gates (is_scratch_file, len(projects) >= 2).
    """
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    session_files: dict[str, set[str]] = defaultdict(set)
    for row in conn.execute(
        """
        SELECT t.session_id, t.input_params
        FROM tool_uses t JOIN sessions s ON s.session_id = t.session_id
        WHERE t.tool_name IN ('Edit','Write','Read') AND t.input_params IS NOT NULL
        """
    ):
        try:
            params = json.loads(row["input_params"])
        except (json.JSONDecodeError, TypeError):
            continue
        fp = params.get("file_path") or params.get("path")
        if fp:
            session_files[row["session_id"]].add(fp)
    conn.close()

    pair_count: Counter[tuple[str, str]] = Counter()
    for files in session_files.values():
        fs = sorted(files)
        for i in range(len(fs)):
            for j in range(i + 1, len(fs)):
                pair_count[(fs[i], fs[j])] += 1
    return sum(1 for n in pair_count.values() if n >= MIN_FREQUENCY)


def mine_gated(db_path: Path):
    pa = PatternAnalyzer(db_path, min_frequency=MIN_FREQUENCY,
                         min_score=MIN_SCORE, emit_file_associations=True)
    return pa.analyze()


def apply_pattern_gate(patterns) -> dict[str, dict[str, int]]:
    """Survivors of the shared pattern-level gate per family, over baseline rows."""
    out: dict[str, dict[str, int]] = {}
    for p in patterns:
        fam = p.pattern_type.value
        d = out.setdefault(fam, {"total": 0, "kept": 0})
        d["total"] += 1
        if not pattern_is_low_value(fam, p.tool_sequence, p.metadata):
            d["kept"] += 1
    return out


def error_recovery_survivor_breakdown(patterns):
    kept = [p for p in patterns
            if p.pattern_type.value == "error_recovery"
            and not pattern_is_low_value("error_recovery", p.tool_sequence, p.metadata)]
    types = Counter(p.metadata.get("error_type", "unknown") for p in kept)
    return dict(sorted(types.items(), key=lambda kv: -kv[1]))


def failure_provenance(db_path: Path) -> dict:
    """Bash error rows (analyzer's error query, restricted to Bash) and the
    share whose command is trivial (g_cmd == 0)."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    total = trivial = 0
    for row in conn.execute(
        """
        SELECT t.input_params FROM tool_uses t
        WHERE t.tool_name = 'Bash' AND t.input_params IS NOT NULL AND (
          t.output LIKE '%error%' OR t.output LIKE '%Error%' OR t.output LIKE '%ERROR%'
          OR t.output LIKE '%failed%' OR t.output LIKE '%Failed%')
        """
    ):
        try:
            cmd = json.loads(row["input_params"]).get("command", "")
        except (json.JSONDecodeError, TypeError):
            cmd = ""
        if not cmd:
            continue
        total += 1
        if command_signal(cmd) == 0.0:
            trivial += 1
    conn.close()
    return {"bash_error_rows": total, "trivial_command_failures": trivial,
            "trivial_share": round(trivial / total, 4) if total else None}


def gcmd_histogram(baseline_patterns) -> dict:
    """g_cmd distribution over baseline command patterns (Table 2 input)."""
    hist: Counter[float] = Counter()
    rows = []
    for p in baseline_patterns:
        if p.pattern_type.value != "command_pattern":
            continue
        cmd = p.metadata.get("command") or p.tool_sequence
        sig = command_signal(normalize_command(cmd))
        hist[sig] += 1
        rows.append({"command": normalize_command(cmd), "g_cmd": sig})
    return {"histogram": {str(k): v for k, v in sorted(hist.items())},
            "rows": sorted(rows, key=lambda r: (-r["g_cmd"], r["command"]))}


def top_baseline_commands(db_path: Path, k: int = 12):
    """Most frequent normalized commands by distinct-session count (ungated)."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    seen: set[tuple[str, str]] = set()
    freq: Counter[str] = Counter()
    for row in conn.execute(
        "SELECT session_id, input_params FROM tool_uses WHERE tool_name='Bash' AND input_params IS NOT NULL"
    ):
        try:
            cmd = json.loads(row["input_params"]).get("command", "").strip()
        except (json.JSONDecodeError, TypeError):
            continue
        if not cmd:
            continue
        norm = normalize_command(cmd)
        if not norm:
            continue
        key = (norm, row["session_id"])
        if key not in seen:
            seen.add(key)
            freq[norm] += 1
    conn.close()
    return freq.most_common(k)


def main() -> None:
    db_path = Path(sys.argv[1])
    out_path = Path(sys.argv[2])

    baseline = mine_baseline(db_path)
    base_counts = counts_by_type(baseline)
    base_counts["file_association"] = mine_baseline_file_assocs(db_path)

    gated = mine_gated(db_path)
    gated_counts = counts_by_type(gated)
    gated_counts.setdefault("file_association", 0)

    pattern_gate = apply_pattern_gate(baseline)

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    corpus = {
        "sessions": conn.execute("select count(*) from sessions").fetchone()[0],
        "messages": conn.execute("select count(*) from messages").fetchone()[0],
        "tool_uses": conn.execute("select count(*) from tool_uses").fetchone()[0],
        "episodes": conn.execute("select count(*) from episodes").fetchone()[0],
        "episode_sessions": conn.execute(
            "select count(distinct session_id) from episodes").fetchone()[0],
        "projects": conn.execute(
            "select count(distinct project_name) from sessions").fetchone()[0],
    }
    conn.close()

    result = {
        "corpus": corpus,
        "min_frequency": MIN_FREQUENCY,
        "baseline_counts": base_counts,
        "gated_mined_counts": gated_counts,
        "pattern_gate_on_baseline": pattern_gate,
        "error_recovery_survivor_types": error_recovery_survivor_breakdown(baseline),
        "gated_command_patterns": sorted(
            p.metadata.get("command", p.tool_sequence) for p in gated
            if p.pattern_type.value == "command_pattern"),
        "failure_provenance": failure_provenance(db_path),
        "gcmd_over_baseline_commands": gcmd_histogram(baseline),
        "top_baseline_commands": top_baseline_commands(db_path),
    }
    out_path.write_text(json.dumps(result, indent=2))
    print(json.dumps({k: v for k, v in result.items()
                      if k not in ("gcmd_over_baseline_commands",)}, indent=2))


if __name__ == "__main__":
    main()
