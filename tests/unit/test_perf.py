"""Recall latency guard — pre-registered falsifier G8.

p95 of `recall_skills(q, k=5)` must stay under 50 ms with 20 000 skills.
If this fails, report the measured number; do not weaken the assertion.
"""

import random
import sqlite3
import time
from pathlib import Path

import pytest

from mem2skills.db import init_database
from mem2skills.db.queries import recall_skills

SKILL_COUNT = 20_000
QUERY_COUNT = 100
P95_BUDGET_MS = 50.0

_VOCAB = [
    "pytest", "docker", "migration", "sqlite", "refactor", "fixture", "async",
    "commit", "rebase", "coverage", "schema", "endpoint", "parser", "cache",
    "logging", "pipeline", "template", "release", "typecheck", "benchmark",
]


def _seed_skills(conn: sqlite3.Connection) -> None:
    rng = random.Random(1234)
    rows = []
    for i in range(SKILL_COUNT):
        words = rng.sample(_VOCAB, 5)
        rows.append((
            f"sk-{i}",
            f"{words[0]}-{words[1]}-{i}",
            f"{words[0]} {words[1]} {i}",
            f"how to {words[2]} the {words[3]} using {words[4]}",
            "active",
        ))
    conn.executemany(
        "INSERT INTO skills (skill_id, skill_name, display_name, description, state) "
        "VALUES (?,?,?,?,?)",
        rows,
    )
    conn.commit()


@pytest.mark.unit
def test_recall_latency_20k(temp_dir: Path) -> None:
    conn = init_database(temp_dir / "perf.db")
    try:
        _seed_skills(conn)
        assert conn.execute("SELECT COUNT(*) FROM skills_fts").fetchone()[0] == SKILL_COUNT

        rng = random.Random(99)
        queries = [
            " ".join(rng.sample(_VOCAB, 3)) for _ in range(QUERY_COUNT)
        ]

        latencies_ms = []
        for q in queries:
            start = time.perf_counter()
            recall_skills(conn, q, k=5)
            latencies_ms.append((time.perf_counter() - start) * 1000.0)

        latencies_ms.sort()
        p95 = latencies_ms[int(0.95 * (QUERY_COUNT - 1))]
        assert p95 < P95_BUDGET_MS, f"G8 fired: p95={p95:.2f} ms at {SKILL_COUNT} skills"
    finally:
        conn.close()


@pytest.mark.unit
def test_recall_latency_20k_with_impression_logging(temp_dir: Path) -> None:
    """G8 again with the learning loop on: the spool must not blow the budget.

    Impression logging is the only thing the loop adds to the prompt path, so the
    budget is re-measured over query + trial lookup + spool append together.
    """
    from mem2skills.core import impressions
    from mem2skills.db.queries import recall_terms, recall_trial_candidates

    conn = init_database(temp_dir / "perf_learn.db")
    spool = temp_dir / "impressions.jsonl"
    try:
        _seed_skills(conn)

        rng = random.Random(99)
        queries = [" ".join(rng.sample(_VOCAB, 3)) for _ in range(QUERY_COUNT)]

        latencies_ms = []
        for q in queries:
            start = time.perf_counter()
            rows = recall_skills(conn, q, k=4)
            rows += recall_trial_candidates(conn, q, k=1)
            query_hash, term_count = impressions.query_fingerprint(recall_terms(q))
            recalled_at = impressions.utc_now()
            impressions.append_impressions(
                spool,
                [
                    {
                        "skill_id": row["skill_id"], "session_key": "sess-perf",
                        "project_name": "proj", "query_hash": query_hash,
                        "term_count": term_count, "rank": position,
                        "state_at_recall": row["state"], "rendered": 1,
                        "recalled_at": recalled_at,
                    }
                    for position, row in enumerate(rows, start=1)
                ],
                max_bytes=64 * 1024 * 1024,
            )
            latencies_ms.append((time.perf_counter() - start) * 1000.0)

        assert spool.exists() and spool.stat().st_size > 0

        latencies_ms.sort()
        p95 = latencies_ms[int(0.95 * (QUERY_COUNT - 1))]
        assert p95 < P95_BUDGET_MS, (
            f"G8 fired with impression logging: p95={p95:.2f} ms at {SKILL_COUNT} skills"
        )
    finally:
        conn.close()
