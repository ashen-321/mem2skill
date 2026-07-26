"""Frozen-snapshot fixtures for the W3 recall ablation.

The ablation never touches the live user database. The operator supplies an
explicit, frozen copy (W0.2) via the ``M2S_EVAL_DB`` environment variable, or
drops one at ``tests/fixtures/eval_snapshot.db``. The snapshot is opened
read-only through a ``file:...?mode=ro`` URI and its sha256 is reported so a
run can be reproduced.

Every fixture here skips loudly rather than improvising: an ablation run on the
wrong corpus is worse than no run at all.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

ENV_VAR = "M2S_EVAL_DB"
FALLBACK_SNAPSHOT = Path(__file__).resolve().parents[1] / "fixtures" / "eval_snapshot.db"
LIVE_DB = Path.home() / ".claude" / "mem2skills" / "mem2skills.db"
MIN_SCHEMA_VERSION = 5


@pytest.fixture(scope="session")
def eval_db_path() -> Path:
    """Resolve the frozen snapshot, or skip with the precondition that failed."""
    raw = os.environ.get(ENV_VAR)
    if raw:
        path = Path(raw).expanduser()
        # Checked before anything touches the file: this suite never reads the
        # live database, not even read-only.
        if path.resolve() == LIVE_DB.resolve():
            pytest.fail(
                f"{ENV_VAR} points at the live user database ({LIVE_DB}). "
                "Copy it to a frozen snapshot first (W0.2) and re-run."
            )
        if not path.is_file():
            pytest.skip(f"{ENV_VAR}={raw} does not exist: point it at a frozen snapshot (W0.2)")
    elif FALLBACK_SNAPSHOT.is_file():
        path = FALLBACK_SNAPSHOT
    else:
        pytest.skip(
            f"no frozen snapshot: set {ENV_VAR}=/path/to/snapshot.db "
            f"(or place one at {FALLBACK_SNAPSHOT}). "
            "The live database is never read by this suite."
        )

    return path.resolve()


@pytest.fixture(scope="session")
def snapshot_sha256(eval_db_path: Path) -> str:
    """sha256 of the snapshot, recorded with every reported result."""
    digest = hashlib.sha256()
    with eval_db_path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


@pytest.fixture(scope="session")
def eval_conn(eval_db_path: Path) -> Iterator[sqlite3.Connection]:
    """Read-only connection to the frozen snapshot."""
    conn = sqlite3.connect(f"file:{eval_db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        version = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
    except sqlite3.Error as exc:  # not a mem2skills database at all
        conn.close()
        pytest.skip(f"{eval_db_path} is not a mem2skills database ({exc})")
    if (version or 0) < MIN_SCHEMA_VERSION:
        conn.close()
        pytest.skip(
            f"snapshot is schema v{version}, recall ablation needs v{MIN_SCHEMA_VERSION} "
            "(skills_fts); run the v4->v5 migration on the snapshot first"
        )
    has_fts = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='skills_fts'"
    ).fetchone()
    if not has_fts:
        conn.close()
        pytest.skip("snapshot has no skills_fts index: W2 migration not applied to this copy")
    try:
        yield conn
    finally:
        conn.close()
