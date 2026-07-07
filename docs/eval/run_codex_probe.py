#!/usr/bin/env python3
"""Cross-agent portability probe: run the ungated/gated miners on a corpus of
OpenAI Codex CLI rollout logs parsed by the new Codex front-end.

Usage: python run_codex_probe.py <codex_sessions_dir> <work_db> <out_json>
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from mine_baseline_gated import (  # noqa: E402
    counts_by_type,
    failure_provenance,
    mine_baseline,
    mine_baseline_file_assocs,
    mine_gated,
    top_baseline_commands,
)

from mem2skills.adapters.codex_parser import extract_codex_sessions  # noqa: E402


def main() -> None:
    sessions_dir = Path(sys.argv[1])
    db_path = Path(sys.argv[2])
    out_path = Path(sys.argv[3])

    db_path.unlink(missing_ok=True)
    stats = extract_codex_sessions(sessions_dir, db_path)

    baseline = mine_baseline(db_path)
    base_counts = counts_by_type(baseline)
    base_counts["file_association"] = mine_baseline_file_assocs(db_path)
    gated = mine_gated(db_path)
    gated_counts = counts_by_type(gated)
    gated_counts.setdefault("file_association", 0)

    non_pref = {k: v for k, v in base_counts.items() if k != "preference_signal"}
    total = sum(non_pref.values())
    result = {
        "corpus": stats,
        "baseline_counts": base_counts,
        "gated_mined_counts": gated_counts,
        "file_assoc_share": round(base_counts.get("file_association", 0) / total, 4)
        if total else None,
        "gated_command_patterns": sorted(
            p.metadata.get("command", p.tool_sequence) for p in gated
            if p.pattern_type.value == "command_pattern"),
        "top_baseline_commands": top_baseline_commands(db_path),
        "failure_provenance": failure_provenance(db_path),
    }
    out_path.write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
