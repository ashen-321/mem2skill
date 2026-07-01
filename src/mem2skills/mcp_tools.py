"""Core tool logic for MCP server.

Pure functions with no fastmcp dependency — testable without the MCP framework.
"""

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

from mem2skills.config import load_config
from mem2skills.db.queries import get_sessions_summary, get_top_tools, search_tool_uses
from mem2skills.db.schema import get_database_stats


def get_db_path() -> Path:
    """Resolve database path from config."""
    config = load_config()
    return Path(config.get("paths.database"))


def open_readonly(db_path: Path) -> sqlite3.Connection:
    """Open database in read-only mode for concurrent reads."""
    uri = f"file:{db_path}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.execute("PRAGMA busy_timeout = 3000")
    return conn


def m2s_status(db_path: Path | None = None) -> str:
    """Get pipeline health: session/pattern/skill counts and last run info."""
    if db_path is None:
        db_path = get_db_path()
    if not db_path.exists():
        return json.dumps({"error": "Database not initialized. Run 'm2s init' first."})

    conn = open_readonly(db_path)
    try:
        stats = get_database_stats(conn)
        sessions = get_sessions_summary(conn, limit=5)
        top_tools = get_top_tools(conn, limit=5)
        stats["recent_sessions"] = sessions
        stats["top_tools"] = top_tools
        return json.dumps(stats, default=str)
    finally:
        conn.close()


def m2s_search_sessions(
    query: str, project: str = "", limit: int = 20, db_path: Path | None = None
) -> str:
    """Full-text search over tool uses across all sessions."""
    if db_path is None:
        db_path = get_db_path()
    if not db_path.exists():
        return json.dumps({"error": "Database not initialized. Run 'm2s init' first."})

    conn = open_readonly(db_path)
    try:
        results = search_tool_uses(conn, query, project=project or None, limit=min(limit, 500))
        return json.dumps({"count": len(results), "results": results}, default=str)
    except sqlite3.OperationalError as e:
        return json.dumps({"error": f"Search query error: {e}"})
    finally:
        conn.close()


def m2s_run_pipeline(phases: str = "extract") -> str:
    """Run pipeline phases via subprocess."""
    allowed = {"extract", "analyze", "synthesize", "update", "run"}
    requested = [p.strip() for p in phases.split(",")]
    invalid = [p for p in requested if p not in allowed]
    if invalid:
        return json.dumps({"error": f"Invalid phases: {invalid}. Allowed: {sorted(allowed)}"})

    # Forward config path so subprocesses use the same database
    config_path = Path("~/.claude/mem2skills/config.yaml").expanduser()
    base_cmd = [sys.executable, "-m", "mem2skills.cli"]
    if config_path.exists():
        base_cmd.extend(["--config", str(config_path)])

    results = {}
    for phase in requested:
        try:
            proc = subprocess.run(
                base_cmd + [phase],
                capture_output=True,
                text=True,
                timeout=120,
            )
            results[phase] = {
                "success": proc.returncode == 0,
                "stdout": proc.stdout.strip(),
                "stderr": proc.stderr.strip() if proc.returncode != 0 else "",
            }
            if proc.returncode != 0:
                break  # stop pipeline on failure
        except subprocess.TimeoutExpired:
            results[phase] = {"success": False, "error": "Timed out after 120s"}
            break  # stop pipeline on timeout

    return json.dumps(results)
