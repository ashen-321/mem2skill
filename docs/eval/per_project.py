#!/usr/bin/env python3
"""Per-project generality check for the noise-composition finding.

For every project with >= MIN_SESSIONS sessions in the frozen corpus, run the
ungated miner on that project's sessions alone and report the pattern-family
composition, in particular the file-association (project-local co-edit) share.

Usage: python per_project.py <frozen_db> <out_json>
"""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from mine_baseline_gated import (  # noqa: E402
    counts_by_type,
    mine_baseline,
    mine_baseline_file_assocs,
)

MIN_SESSIONS = 5

SCHEMA_TABLES = ["sessions", "messages", "tool_uses", "memory_entries", "episodes"]


def project_subset_db(src: Path, project: str, dst: Path) -> None:
    conn = sqlite3.connect(f"file:{dst}", uri=True)
    conn.execute(f"ATTACH DATABASE 'file:{src}?mode=ro' AS src")
    # Copy schema for the tables the analyzer reads.
    for tbl in SCHEMA_TABLES:
        row = conn.execute(
            "SELECT sql FROM src.sqlite_master WHERE type='table' AND name=?", (tbl,)
        ).fetchone()
        if row and row[0]:
            conn.execute(row[0])
    conn.execute(
        "INSERT INTO sessions SELECT * FROM src.sessions WHERE project_name=?",
        (project,))
    for tbl in ("messages", "tool_uses", "episodes"):
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tbl,)
        ).fetchone():
            conn.execute(
                f"INSERT INTO {tbl} SELECT * FROM src.{tbl} "
                "WHERE session_id IN (SELECT session_id FROM sessions)")
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_entries'"
    ).fetchone():
        try:
            conn.execute("INSERT INTO memory_entries SELECT * FROM src.memory_entries")
        except sqlite3.OperationalError:
            pass
    conn.commit()
    conn.close()


def main() -> None:
    src = Path(sys.argv[1])
    out_path = Path(sys.argv[2])

    conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    projects = [
        (p, n) for p, n in conn.execute(
            "SELECT project_name, COUNT(*) FROM sessions "
            "GROUP BY project_name ORDER BY COUNT(*) DESC")
        if n >= MIN_SESSIONS
    ]
    conn.close()

    results = []
    with tempfile.TemporaryDirectory() as td:
        for project, n_sessions in projects:
            dst = Path(td) / "subset.db"
            dst.unlink(missing_ok=True)
            project_subset_db(src, project, dst)
            patterns = mine_baseline(dst)
            counts = counts_by_type(patterns)
            counts["file_association"] = mine_baseline_file_assocs(dst)
            non_pref = {k: v for k, v in counts.items() if k != "preference_signal"}
            total = sum(non_pref.values())
            fa_share = counts.get("file_association", 0) / total if total else None
            results.append({
                "project": project, "sessions": n_sessions,
                "counts": counts, "non_preference_total": total,
                "file_assoc_share": round(fa_share, 4) if fa_share is not None else None,
            })
            print(f"{project}: sessions={n_sessions} total={total} "
                  f"fa_share={fa_share if fa_share is None else round(fa_share, 3)}")

    shares = [r["file_assoc_share"] for r in results if r["file_assoc_share"] is not None
              and r["non_preference_total"] >= 10]
    summary = {
        "min_sessions": MIN_SESSIONS,
        "n_projects": len(results),
        "fa_share_min": min(shares) if shares else None,
        "fa_share_max": max(shares) if shares else None,
        "fa_share_over_half": sum(1 for s in shares if s > 0.5),
        "n_projects_with_10plus_patterns": len(shares),
    }
    out_path.write_text(json.dumps({"summary": summary, "projects": results}, indent=2))
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
