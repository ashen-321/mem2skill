#!/usr/bin/env python3
"""External LLM-judge baseline for the skill-value gate.

Re-mines the ungated pattern set from the frozen corpus (same code path as
mine_baseline_gated.py), builds redacted pattern descriptors, and asks an LLM
judge to label each pattern as transferable or not. Reports gate-vs-judge
agreement and gate precision/recall treating the judge as reference.

Judge = `claude -p` (non-interactive; model recorded from response metadata).
Descriptors pass through the project's own privacy redactor before egress.

Usage:
  python llm_judge.py <frozen_db> <out_json>              # full run
  python llm_judge.py <frozen_db> <out_json> --dry-run    # descriptors only
"""

from __future__ import annotations

import json
import random
import sqlite3
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from mine_baseline_gated import mine_baseline  # noqa: E402

from mem2skills.core.skill_value import pattern_is_low_value  # noqa: E402
from mem2skills.privacy.redactor import create_redactor  # noqa: E402

SEED = 20260706
FILE_ASSOC_SAMPLE = 100
BATCH = 20

PROMPT_HEADER = """\
You are auditing patterns mined from a software agent's session logs.
A pattern is TRANSFERABLE if it captures a reusable procedure that would help
the same agent on FUTURE tasks in OTHER projects if packaged as a skill
(e.g., a build/test/debug procedure, a classified error-recovery routine, a
multi-tool orchestration workflow). A pattern is NOT transferable if it is
routine shell navigation, a generic read-edit loop, a project-local file
co-edit, or a user preference (preferences belong in memory, not skills).

For EACH numbered pattern below, output one JSON object per line (JSONL, no
markdown fences, no commentary) with fields:
  {"id": <number>, "transferable": true|false, "reason": "<one short sentence>"}

Patterns:
"""


def mine_file_assoc_rows(db_path: Path) -> list[dict]:
    """Ungated file co-edit pairs (>=2 sessions) with project metadata."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    session_files: dict[str, set[str]] = defaultdict(set)
    session_project: dict[str, str] = {}
    for row in conn.execute(
        """
        SELECT t.session_id, s.project_name as project, t.input_params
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
            session_project[row["session_id"]] = row["project"]
    conn.close()

    pair_sessions: dict[tuple[str, str], list[str]] = defaultdict(list)
    for sid, files in session_files.items():
        fs = sorted(files)
        for i in range(len(fs)):
            for j in range(i + 1, len(fs)):
                pair_sessions[(fs[i], fs[j])].append(sid)
    rows = []
    for (a, b), sids in sorted(pair_sessions.items()):
        if len(sids) < 2:
            continue
        projects = sorted({session_project[s] for s in sids})
        rows.append({"file_a": a, "file_b": b, "frequency": len(sids),
                     "projects": projects})
    return rows


def build_descriptors(db_path: Path) -> list[dict]:
    patterns = mine_baseline(db_path)
    rng = random.Random(SEED)
    fam: dict[str, list] = {}
    for p in patterns:
        fam.setdefault(p.pattern_type.value, []).append(p)

    selected = []
    for family, plist in sorted(fam.items()):
        plist = sorted(plist, key=lambda p: p.description or "")
        if family == "file_association" and len(plist) > FILE_ASSOC_SAMPLE:
            plist = rng.sample(plist, FILE_ASSOC_SAMPLE)
        selected.extend(plist)

    fa_rows = mine_file_assoc_rows(db_path)
    if len(fa_rows) > FILE_ASSOC_SAMPLE:
        fa_rows = rng.sample(fa_rows, FILE_ASSOC_SAMPLE)

    red = create_redactor()
    descriptors = []
    for fa in fa_rows:
        i = len(descriptors)
        fields = {
            "family": "file_association",
            "description": f"File association: {fa['file_a']} <-> {fa['file_b']}",
            "tool_sequence": f"{fa['file_a']}|{fa['file_b']}",
            "frequency": fa["frequency"],
            "n_projects": len(fa["projects"]),
            "file_a": fa["file_a"], "file_b": fa["file_b"],
        }
        meta = {"file_a": fa["file_a"], "file_b": fa["file_b"],
                "projects": fa["projects"]}
        gate = not pattern_is_low_value("file_association",
                                        fields["tool_sequence"], meta)
        for k, v in fields.items():
            if isinstance(v, str):
                fields[k] = red.redact(v)
        descriptors.append({"id": i, "fields": fields,
                            "gate_transferable": gate, "is_preference": False})

    for p in selected:
        i = len(descriptors)
        meta = p.metadata or {}
        fields = {
            "family": p.pattern_type.value,
            "description": p.description,
            "tool_sequence": p.tool_sequence,
            "frequency": p.frequency,
            "n_projects": len(meta.get("projects", [])) or len(p.context_tags or []),
        }
        if p.pattern_type.value == "error_recovery":
            fields["error_type"] = meta.get("error_type", "unknown")
        if p.pattern_type.value == "command_pattern":
            fields["command"] = meta.get("command", p.tool_sequence)
        if p.pattern_type.value == "file_association":
            fields["file_a"] = meta.get("file_a", "")
            fields["file_b"] = meta.get("file_b", "")
        # Redact every string field before egress.
        for k, v in fields.items():
            if isinstance(v, str):
                fields[k] = red.redact(v)
        descriptors.append({
            "id": i,
            "fields": fields,
            "gate_transferable": (
                p.pattern_type.value != "preference_signal"
                and not pattern_is_low_value(p.pattern_type.value, p.tool_sequence, meta)
            ),
            "is_preference": p.pattern_type.value == "preference_signal",
        })
    return descriptors


def render_batch(batch: list[dict]) -> str:
    lines = [PROMPT_HEADER]
    for d in batch:
        f = d["fields"]
        parts = [f"[{d['id']}] family={f['family']}"]
        for k in ("command", "error_type", "file_a", "file_b"):
            if f.get(k):
                parts.append(f"{k}={f[k]}")
        if f["family"] in ("tool_sequence", "error_recovery") and f.get("tool_sequence"):
            parts.append(f"tools={f['tool_sequence']}")
        parts.append(f"freq={f['frequency']} projects={f['n_projects']}")
        parts.append(f"desc={f['description']}")
        lines.append(" | ".join(parts))
    return "\n".join(lines)


def call_judge(prompt: str) -> tuple[list[dict], str]:
    proc = subprocess.run(
        ["claude", "-p", "--output-format", "json", "--max-turns", "1",
         "--tools", ""],
        input=prompt, capture_output=True, text=True, timeout=600,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"claude -p failed: {proc.stderr[:500]}")
    envelope = json.loads(proc.stdout)
    text = envelope.get("result", "")
    model = envelope.get("modelUsage") or envelope.get("model") or "unknown"
    if isinstance(model, dict):
        model = ";".join(model.keys())
    verdicts = []
    for line in text.splitlines():
        line = line.strip().strip("`")
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
            if "id" in obj and "transferable" in obj:
                verdicts.append(obj)
        except json.JSONDecodeError:
            continue
    return verdicts, str(model)


def main() -> None:
    db_path = Path(sys.argv[1])
    out_path = Path(sys.argv[2])
    dry = "--dry-run" in sys.argv

    descriptors = build_descriptors(db_path)
    print(f"{len(descriptors)} descriptors "
          f"({sum(1 for d in descriptors if d['gate_transferable'])} gate-transferable)")

    if dry:
        out_path.write_text(json.dumps({"descriptors": descriptors}, indent=2))
        print(render_batch(descriptors[:5]))
        return

    verdict_by_id: dict[int, dict] = {}
    models = set()
    for start in range(0, len(descriptors), BATCH):
        batch = descriptors[start:start + BATCH]
        verdicts, model = call_judge(render_batch(batch))
        models.add(model)
        for v in verdicts:
            verdict_by_id[int(v["id"])] = v
        print(f"batch {start // BATCH}: {len(verdicts)}/{len(batch)} verdicts")

    # Metrics (exclude preference signals — exempt by design; report separately)
    tp = fp = fn = tn = 0
    per_family: dict[str, dict[str, int]] = {}
    disagreements = []
    missing = 0
    pref_judge_transferable = 0
    for d in descriptors:
        v = verdict_by_id.get(d["id"])
        if v is None:
            missing += 1
            continue
        judge = bool(v["transferable"])
        if d["is_preference"]:
            pref_judge_transferable += judge
            continue
        gate = d["gate_transferable"]
        fam = d["fields"]["family"]
        cell = per_family.setdefault(fam, {"tp": 0, "fp": 0, "fn": 0, "tn": 0})
        if gate and judge:
            tp += 1; cell["tp"] += 1
        elif gate and not judge:
            fp += 1; cell["fp"] += 1
        elif not gate and judge:
            fn += 1; cell["fn"] += 1
            disagreements.append({"kind": "gate_dropped_judge_kept",
                                  "fields": d["fields"], "reason": v.get("reason")})
        else:
            tn += 1; cell["tn"] += 1
        if gate and not judge:
            disagreements.append({"kind": "gate_kept_judge_dropped",
                                  "fields": d["fields"], "reason": v.get("reason")})

    n = tp + fp + fn + tn
    result = {
        "seed": SEED, "batch_size": BATCH, "judge_models": sorted(models),
        "n_judged": n, "missing_verdicts": missing,
        "confusion": {"tp": tp, "fp": fp, "fn": fn, "tn": tn},
        "agreement": round((tp + tn) / n, 4) if n else None,
        "gate_precision_vs_judge": round(tp / (tp + fp), 4) if tp + fp else None,
        "gate_recall_vs_judge": round(tp / (tp + fn), 4) if tp + fn else None,
        "per_family": per_family,
        "preference_signals_judged_transferable": pref_judge_transferable,
        "disagreements": disagreements,
    }
    out_path.write_text(json.dumps(result, indent=2))
    print(json.dumps({k: v for k, v in result.items() if k != "disagreements"}, indent=2))


if __name__ == "__main__":
    main()
