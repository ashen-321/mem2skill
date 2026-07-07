#!/usr/bin/env python3
"""Generate the human-annotation instrument for the gate precision/recall study.

Produces a blind, stratified 150-pattern CSV (no gate decisions visible) plus a
separate answer key with the gate's judgments, for 2-3 independent annotators.

Usage: python make_annotation_pack.py <frozen_db> <out_dir>
"""

from __future__ import annotations

import csv
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from llm_judge import build_descriptors  # noqa: E402

SEED = 20260706
TARGET = 150


def main() -> None:
    db_path = Path(sys.argv[1])
    out_dir = Path(sys.argv[2])
    out_dir.mkdir(parents=True, exist_ok=True)

    descriptors = build_descriptors(db_path)
    rng = random.Random(SEED)

    by_family: dict[str, list[dict]] = {}
    for d in descriptors:
        by_family.setdefault(d["fields"]["family"], []).append(d)

    # Stratified: all command/error/sequence rows; fill remainder with
    # file associations and preference signals proportionally.
    core = (by_family.get("command_pattern", [])
            + by_family.get("error_recovery", [])
            + by_family.get("tool_sequence", []))
    remainder = TARGET - len(core)
    fa = by_family.get("file_association", [])
    pref = by_family.get("preference_signal", [])
    n_fa = min(len(fa), max(0, remainder - min(10, len(pref))))
    n_pref = max(0, remainder - n_fa)
    sample = core + rng.sample(fa, n_fa) + rng.sample(pref, min(n_pref, len(pref)))
    rng.shuffle(sample)

    with open(out_dir / "patterns_blind.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["item", "family", "descriptor", "frequency", "n_projects",
                    "transferable (yes/no)", "notes"])
        for i, d in enumerate(sample):
            fl = d["fields"]
            parts = []
            for k in ("command", "error_type", "file_a", "file_b"):
                if fl.get(k):
                    parts.append(f"{k}={fl[k]}")
            if fl["family"] in ("tool_sequence", "error_recovery") and fl.get("tool_sequence"):
                parts.append(f"tools={fl['tool_sequence']}")
            w.writerow([i, fl["family"], "; ".join(parts) or fl["description"],
                        fl["frequency"], fl["n_projects"], "", ""])

    key = {i: {"gate_transferable": d["gate_transferable"],
               "is_preference": d["is_preference"],
               "family": d["fields"]["family"]}
           for i, d in enumerate(sample)}
    (out_dir / "answer_key_gate.json").write_text(json.dumps(key, indent=2))

    (out_dir / "GUIDELINES.md").write_text("""\
# Annotation Guidelines: Pattern Transferability

You are judging patterns mined from a software agent's session logs.

**Question per item:** would this pattern, packaged as an agent skill, help the
same agent on *future tasks in other projects*? Answer `yes` or `no` in the
`transferable` column of `patterns_blind.csv`. Use `notes` for uncertainty.

Mark **yes** when the pattern captures:
- a build / test / deploy / debugging procedure (e.g., a test invocation with
  its typical repair loop);
- a classified error-recovery routine (a recognizable error type with a
  recovery sequence);
- a multi-tool orchestration or research workflow that recurs across projects.

Mark **no** when the pattern is:
- routine shell navigation or file viewing;
- a generic read-edit loop with no distinguishing procedure;
- a file co-edit that is specific to one repository's layout;
- a user preference about style or workflow (belongs in memory, not skills).

Rules: work independently; do not discuss items with other annotators until
all sheets are submitted; judge only from the descriptor shown. There are 150
items; expect 60-90 minutes.

Analysis protocol (pre-registered): with 2-3 completed sheets we compute
inter-annotator agreement (Cohen's or Fleiss' kappa) and the gate's precision
and recall against the annotator majority (`answer_key_gate.json` holds the
gate's decisions; annotators must not see it).
""")
    print(f"Wrote {len(sample)} items to {out_dir}/patterns_blind.csv "
          f"(+ GUIDELINES.md, answer_key_gate.json)")
    fam_counts = {}
    for d in sample:
        fam_counts[d["fields"]["family"]] = fam_counts.get(d["fields"]["family"], 0) + 1
    print("strata:", fam_counts)


if __name__ == "__main__":
    main()
