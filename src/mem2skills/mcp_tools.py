"""Core tool logic for MCP server.

Pure functions with no fastmcp dependency — testable without the MCP framework.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from mem2skills.config import Config, load_config
from mem2skills.db.queries import (
    get_sessions_summary,
    get_top_tools,
    recall_skills,
    search_tool_uses,
)
from mem2skills.db.schema import get_database_stats

if TYPE_CHECKING:
    from mem2skills.adapters.obsidian import ObsidianRestClient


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


def m2s_recall(query: str, k: int = 5, db_path: Path | None = None) -> str:
    """Rank installed (active) skills against a free-text task description."""
    if db_path is None:
        db_path = get_db_path()
    if not db_path.exists():
        return json.dumps({"error": "Database not initialized. Run 'm2s init' first."})

    conn = open_readonly(db_path)
    try:
        results = recall_skills(conn, query, k=min(k, 50), state="active")
        return json.dumps({"count": len(results), "results": results}, default=str)
    except sqlite3.OperationalError as e:
        return json.dumps({"error": f"Recall query error: {e}"})
    finally:
        conn.close()


def m2s_run_pipeline(phases: str = "extract") -> str:
    """Run pipeline phases via subprocess."""
    allowed = {"extract", "analyze", "synthesize", "update", "learn", "run"}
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


def _obsidian_rest_client(config: Config) -> ObsidianRestClient | None:
    """Build the optional Obsidian Local REST API client from config."""
    from mem2skills.adapters.obsidian import ObsidianRestClient

    api_key_env = config.get("obsidian.rest_api.api_key_env", "OBSIDIAN_API_KEY")
    api_key = os.environ.get(api_key_env, "")
    if not api_key:
        return None
    return ObsidianRestClient(
        base_url=config.get("obsidian.rest_api.base_url", "http://127.0.0.1:27123"),
        api_key=api_key,
        verify_tls=bool(config.get("obsidian.rest_api.verify_tls", False)),
    )


def m2s_obsidian_sync(
    vault: str = "",
    via: str = "files",
    config_path: Path | None = None,
) -> str:
    """Export the mem2skills graph through the Obsidian adapter."""
    from mem2skills.adapters.obsidian import ObsidianRestError, ObsidianVaultExporter
    from mem2skills.privacy.redactor import Redactor

    if via not in {"files", "rest"}:
        return json.dumps({"error": "Invalid transport. Use 'files' or 'rest'."})

    config = load_config(config_path)
    db_path = Path(config.get("paths.database"))
    if not db_path.exists():
        return json.dumps({"error": "Database not initialized. Run 'm2s init' first."})

    redactor = Redactor(
        entropy_threshold=config.get("privacy.entropy_threshold", 3.5),
        anonymize_paths=config.get("privacy.anonymize_paths", True),
        redact_secrets=config.get("privacy.redact_secrets", True),
        project_roots=config.get("privacy.project_roots", []),
    )
    conn = open_readonly(db_path)
    try:
        folder = config.get("obsidian.folder", "mem2skills")
        exporter = ObsidianVaultExporter(conn, redactor, folder=folder)
        if via == "rest":
            client = _obsidian_rest_client(config)
            if client is None:
                api_key_env = config.get("obsidian.rest_api.api_key_env", "OBSIDIAN_API_KEY")
                return json.dumps(
                    {
                        "error": (
                            f"No API key in ${api_key_env}. Enable Obsidian's "
                            "Local REST API plugin and export its key."
                        )
                    }
                )
            stats = exporter.sync_to_rest(client)
        else:
            configured_vault = vault or config.get("obsidian.vault")
            if not configured_vault:
                return json.dumps(
                    {"error": ("No vault path. Pass vault or set obsidian.vault in config.")}
                )
            vault_root = Path(str(configured_vault)).expanduser()
            if not vault_root.is_dir():
                return json.dumps({"error": f"Vault directory not found: {vault_root}"})
            stats = exporter.sync_to_files(vault_root)
        return json.dumps(
            {
                "transport": via,
                "written": stats.written,
                "unchanged": stats.unchanged,
                "home": f"{folder}/Home",
            }
        )
    except (ObsidianRestError, OSError, sqlite3.Error) as exc:
        return json.dumps({"error": str(exc)})
    finally:
        conn.close()


def m2s_obsidian_open(note: str = "Home", config_path: Path | None = None) -> str:
    """Open an exported note through REST, with an Obsidian URI fallback."""
    from mem2skills.adapters.obsidian import ObsidianRestError, obsidian_open_uri

    config = load_config(config_path)
    folder = config.get("obsidian.folder", "mem2skills")
    note_path = note if note.startswith(f"{folder}/") else f"{folder}/{note}"

    rest_error = ""
    client = _obsidian_rest_client(config)
    if client is not None:
        try:
            client.open_note(f"{note_path}.md")
            return json.dumps({"opened": True, "transport": "rest", "note": note_path})
        except ObsidianRestError as exc:
            rest_error = str(exc)

    vault_root = config.get("obsidian.vault")
    vault_name = Path(str(vault_root)).expanduser().name if vault_root else ""
    if not vault_name:
        result = {"error": "Cannot build Obsidian URI: set obsidian.vault in config."}
        if rest_error:
            result["rest_error"] = rest_error
        return json.dumps(result)

    result: dict[str, object] = {
        "opened": False,
        "transport": "uri",
        "note": note_path,
        "uri": obsidian_open_uri(vault_name, note_path),
    }
    if rest_error:
        result["rest_error"] = rest_error
    return json.dumps(result)


def m2s_graph_audit(config_path: Path | None = None) -> str:
    """Run the structural checks (KG1-KG5) that gate promotion. Read-only."""
    from mem2skills.core import graph_audit

    config = load_config(config_path)
    db_path = Path(config.get("paths.database"))
    if not db_path.exists():
        return json.dumps({"error": "Database not initialized. Run 'm2s init' first."})

    conn = open_readonly(db_path)
    try:
        report = graph_audit.audit_graph(
            conn, folder=config.get("obsidian.folder", "mem2skills"), config=config
        )
    except sqlite3.Error as exc:
        return json.dumps({"error": str(exc)})
    finally:
        conn.close()
    return json.dumps({"summary": report.summary, "blocked": report.blocked})
