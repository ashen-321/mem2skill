"""Read-only data access for the mem2skills demo.

Two backends, same interface:

* **LiveDB** — opens the real ``mem2skills.db`` read-only (immutable URI, so the
  demo can never mutate your data) and runs plain SQL. Per-session message/tool
  counts are *computed by join* because the stored ``sessions.message_count``
  columns are 0 in older DBs.
* **Snapshot** — loads a bundled, pre-redacted ``sample_data/snapshot.json`` so a
  fresh clone with no local mem2skills history still has something to show.

``get_source()`` picks LiveDB if a populated DB is found, else the snapshot.

Everything returned here is additionally passed through a light defensive scrub
(home dirs, the current username) so the UI never renders raw PII even if an
older DB predates mem2skills' redaction fixes.
"""

from __future__ import annotations

import getpass
import json
import os
import re
import sqlite3
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

HERE = Path(__file__).resolve().parent
SNAPSHOT_PATH = HERE / "sample_data" / "snapshot.json"

# Candidate DB locations, most-canonical first. Mirrors config.py defaults.
_DB_CANDIDATES = [
    "~/.claude/mem2skills/mem2skills.db",
    "/data/mem2skills/mem2skills.db",
    "../mem2skills.db",
]


# ---------------------------------------------------------------------------
# Defensive redaction (belt-and-suspenders on top of the pipeline's own pass)
# ---------------------------------------------------------------------------

_HOME = str(Path.home())
_USER = getpass.getuser()
_SCRUBS = [
    (re.compile(re.escape(_HOME)), "~"),
    (re.compile(rf"/home/{re.escape(_USER)}\b"), "/home/<user>"),
    (re.compile(rf"/Users/{re.escape(_USER)}\b"), "/Users/<user>"),
    (re.compile(rf"\b{re.escape(_USER)}\b"), "<user>") if len(_USER) > 2 else (None, None),
]
_SCRUBS = [(p, r) for p, r in _SCRUBS if p is not None]


def scrub(value: Any) -> Any:
    """Recursively replace local home/username markers in strings."""
    if isinstance(value, str):
        out = value
        for pat, repl in _SCRUBS:
            out = pat.sub(repl, out)
        return out
    if isinstance(value, list):
        return [scrub(v) for v in value]
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items()}
    return value


def _loads(raw: Optional[str], default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return default


def _empty_obsidian(reason: str) -> dict:
    return {"available": False, "reason": reason, "counts": {}, "edges_total": 0,
            "unresolved_links": 0, "graph": {"nodes": [], "edges": []}, "sample_note": None}


_WIKILINK = re.compile(r"\[\[([^\]|]+)(?:\|[^\]]*)?\]\]")


def _summarize_notes(notes: list) -> dict:
    """Reduce the exporter's VaultNote list to a JSON graph summary.

    The Home index note links to *every* note by design, so it is excluded
    from the preview graph — otherwise one hub node hides the real
    memory → pattern → skill → project structure.
    """
    paths = {n.path for n in notes}
    kinds: dict[str, int] = {}
    links: dict[str, list[str]] = {}
    edges: list[tuple[str, str]] = []
    # Wikilinks present in the *source memory text* that point outside the
    # exported corpus (e.g. personal memories never promoted into the DB).
    # Not exporter-generated links — those all resolve by construction.
    unresolved = 0
    home = None
    for n in notes:
        kind = n.frontmatter.get("kind", "?")
        kinds[kind] = kinds.get(kind, 0) + 1
        targets = _WIKILINK.findall(n.body)
        links[n.path] = targets
        unresolved += sum(1 for t in targets if t not in paths)
        if kind == "index":
            home = n.path
            continue
        edges.extend((n.path, t) for t in targets if t in paths)

    degree: dict[str, int] = {}
    for s, t in edges:
        degree[s] = degree.get(s, 0) + 1
        degree[t] = degree.get(t, 0) + 1

    # Stratified preview: pure degree ranking would show only hub projects and
    # their skills; reserving slots per kind keeps the memory → pattern →
    # skill → project story visible. Connected notes first within each kind.
    by_path = {n.path: n for n in notes}
    quota = {"memory": 40, "pattern": 30, "skill": 30, "project": 15}
    default_quota = 5
    grouped: dict[str, list[str]] = {}
    for p in paths - ({home} if home else set()):
        grouped.setdefault(by_path[p].frontmatter.get("kind", "?"), []).append(p)
    keep: list[str] = []
    for kind, members in sorted(grouped.items()):
        members.sort(key=lambda p: (-degree.get(p, 0), p))
        keep.extend(members[:quota.get(kind, default_quota)])
    index = {p: i for i, p in enumerate(keep)}
    nodes = [{
        "label": p.rsplit("/", 1)[-1],
        "kind": by_path[p].frontmatter.get("kind", "?"),
        "degree": degree.get(p, 0),
    } for p in keep]
    preview_edges = [[index[s], index[t]] for s, t in edges
                     if s in index and t in index][:400]

    # Sample note: the best-connected memory shows the redaction + linking story.
    sample = None
    memory_notes = [n for n in notes if n.frontmatter.get("kind") == "memory"]
    pool = memory_notes or [n for n in notes if n.frontmatter.get("kind") != "index"]
    if pool:
        best = max(pool, key=lambda n: len(links.get(n.path, [])))
        sample = {"path": best.path, "markdown": best.render()[:1400]}

    return {
        "available": True,
        "counts": {**kinds, "total": len(notes)},
        "edges_total": len(edges),
        "unresolved_links": unresolved,
        "graph": {"nodes": nodes, "edges": preview_edges,
                  "shown": len(nodes),
                  "of": len(paths) - (1 if home else 0)},
        "sample_note": sample,
    }


def _pattern_gated(pattern_type: str, tool_sequence: Optional[str], metadata: Any) -> Optional[bool]:
    """True if the real pipeline's triviality gate would reject this pattern.

    Uses the actual ``pattern_is_low_value`` from mem2skills so the demo shows
    exactly what synthesis would skip — legacy DB rows are kept for provenance
    but can no longer mint skills. Returns None if mem2skills isn't importable.
    """
    try:
        from mem2skills.core.skill_value import pattern_is_low_value
    except Exception:  # pragma: no cover - partial installs
        return None
    meta = metadata if isinstance(metadata, dict) else _loads(metadata, {})
    try:
        return bool(pattern_is_low_value(pattern_type, tool_sequence, meta))
    except Exception:  # pragma: no cover - defensive
        return None


# ---------------------------------------------------------------------------
# Live database backend
# ---------------------------------------------------------------------------

def _discover_db() -> Optional[Path]:
    # Honour an explicit override first.
    override = os.environ.get("M2S_DEMO_DB")
    cands = [override] if override else []
    cands += _DB_CANDIDATES
    for c in cands:
        if not c:
            continue
        p = Path(c).expanduser()
        if not p.is_absolute():
            p = (HERE / c).resolve()
        if p.exists() and p.stat().st_size > 0:
            return p
    return None


class LiveDB:
    kind = "live"

    def __init__(self, path: Path):
        self.path = path
        # Immutable, read-only: the demo physically cannot write to the DB.
        uri = f"file:{path}?immutable=1&mode=ro"
        self.conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._obsidian_cache: dict | None = None

    def _rows(self, sql: str, params: tuple = ()) -> list[dict]:
        cur = self.conn.execute(sql, params)
        return [dict(r) for r in cur.fetchall()]

    def _one(self, sql: str, params: tuple = ()) -> Any:
        r = self.conn.execute(sql, params).fetchone()
        return r[0] if r else None

    def _has(self, table: str) -> bool:
        return bool(
            self.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone()
        )

    # -- overview -------------------------------------------------------
    def overview(self) -> dict:
        skills_by_state = {
            r["state"]: r["c"]
            for r in self._rows("SELECT state, COUNT(*) c FROM skills GROUP BY state")
        }
        ptypes = self._rows(
            "SELECT pattern_type, COUNT(*) c, ROUND(AVG(score),3) avg_score "
            "FROM patterns GROUP BY pattern_type ORDER BY c DESC"
        )
        tools = self._rows(
            "SELECT tool_name, COUNT(*) c, "
            "SUM(CASE WHEN success=1 THEN 1 ELSE 0 END) ok "
            "FROM tool_uses GROUP BY tool_name ORDER BY c DESC LIMIT 12"
        )
        episodes_by_signal = self._rows(
            "SELECT success_signal, COUNT(*) c FROM episodes "
            "GROUP BY success_signal ORDER BY c DESC"
        ) if self._has("episodes") else []
        return scrub({
            "counts": {
                "sessions": self._one("SELECT COUNT(*) FROM sessions") or 0,
                "messages": self._one("SELECT COUNT(*) FROM messages") or 0,
                "tool_uses": self._one("SELECT COUNT(*) FROM tool_uses") or 0,
                "episodes": (self._one("SELECT COUNT(*) FROM episodes") or 0)
                if self._has("episodes") else 0,
                "patterns": self._one("SELECT COUNT(*) FROM patterns") or 0,
                "skills_total": self._one("SELECT COUNT(*) FROM skills") or 0,
                "skills_active": skills_by_state.get("active", 0),
                "skills_staged": skills_by_state.get("staged", 0),
                "skills_retired": skills_by_state.get("retired", 0),
                "projects": self._one("SELECT COUNT(DISTINCT project_name) FROM sessions") or 0,
                "transitions": (self._one("SELECT COUNT(*) FROM skill_transitions") or 0)
                if self._has("skill_transitions") else 0,
                "merge_proposals": (self._one("SELECT COUNT(*) FROM skill_merge_proposals") or 0)
                if self._has("skill_merge_proposals") else 0,
            },
            "skills_by_state": skills_by_state,
            "pattern_types": ptypes,
            "top_tools": tools,
            "episodes_by_signal": episodes_by_signal,
            "projects": self._rows(
                "SELECT project_name, COUNT(*) c FROM sessions "
                "GROUP BY project_name ORDER BY c DESC LIMIT 14"
            ),
        })

    # -- sessions -------------------------------------------------------
    def sessions(self, limit: int = 40) -> list[dict]:
        rows = self._rows(
            """
            SELECT s.session_id, s.project_name, s.model, s.git_branch, s.start_time,
                   (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.session_id) AS messages,
                   (SELECT COUNT(*) FROM tool_uses t WHERE t.session_id = s.session_id) AS tool_uses
            FROM sessions s
            ORDER BY tool_uses DESC
            LIMIT ?
            """,
            (limit,),
        )
        return scrub(rows)

    # -- episodes -------------------------------------------------------
    def episodes(self, limit: int = 30) -> list[dict]:
        if not self._has("episodes"):
            return []
        rows = self._rows(
            "SELECT episode_id, project_name, task_intent, observable_outcome, "
            "success_signal, tool_call_count FROM episodes "
            "ORDER BY tool_call_count DESC LIMIT ?",
            (limit,),
        )
        for r in rows:
            r["task_intent"] = (r.get("task_intent") or "").strip()[:240]
            r["observable_outcome"] = (r.get("observable_outcome") or "").strip()[:200]
        return scrub(rows)

    def episode_detail(self, episode_id: str) -> Optional[dict]:
        if not self._has("episodes"):
            return None
        r = self.conn.execute(
            "SELECT bundle_json FROM episodes WHERE episode_id=?", (episode_id,)
        ).fetchone()
        if not r:
            return None
        bundle = _loads(r[0], {})
        # Keep only redaction-safe, display-worthy fields from each tool call.
        calls = []
        for tc in bundle.get("tool_calls", [])[:60]:
            calls.append({
                "tool": tc.get("tool"),
                "command": (tc.get("args") or {}).get("command"),
                "description": (tc.get("args") or {}).get("description"),
                "exit_code": tc.get("exit_code"),
                "error": tc.get("error"),
                "excerpt": (tc.get("output_excerpt") or "")[:200],
            })
        return scrub({
            "episode_id": bundle.get("episode_id"),
            "project_name": bundle.get("project_name"),
            "task_intent": bundle.get("task_intent"),
            "observable_outcome": bundle.get("observable_outcome"),
            "success_signal": bundle.get("success_signal"),
            "tool_calls": calls,
        })

    # -- patterns -------------------------------------------------------
    def patterns(self, limit: int = 60) -> list[dict]:
        rows = self._rows(
            "SELECT pattern_id, pattern_type, name, description, frequency, "
            "ROUND(score,3) score, ROUND(novelty_score,3) novelty_score, status, "
            "tool_sequence, metadata "
            "FROM patterns ORDER BY score DESC, frequency DESC LIMIT ?",
            (limit,),
        )
        for r in rows:
            r["gated"] = _pattern_gated(
                r.get("pattern_type"), r.get("tool_sequence"), r.pop("metadata", None)
            )
            r.pop("tool_sequence", None)
        return scrub(rows)

    # -- skills ---------------------------------------------------------
    def skills(self, limit: int = 300) -> list[dict]:
        rows = self._rows(
            "SELECT skill_id, skill_name, state, tier, ROUND(score,3) score, "
            "frequency, pinned, version, description FROM skills "
            "ORDER BY (state='active') DESC, score DESC LIMIT ?",
            (limit,),
        )
        return scrub(rows)

    def skill_detail(self, skill_id: str) -> Optional[dict]:
        row = self.conn.execute(
            "SELECT * FROM skills WHERE skill_id=? OR skill_name=?",
            (skill_id, skill_id),
        ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["source_projects"] = _loads(d.get("source_projects"), [])
        d["allowed_tools"] = _loads(d.get("allowed_tools"), [])
        # Lifecycle transitions for this skill (the "evolution" trail).
        transitions = []
        if self._has("skill_transitions"):
            transitions = self._rows(
                "SELECT from_state, to_state, from_tier, to_tier, reason, transitioned_at "
                "FROM skill_transitions WHERE skill_id=? ORDER BY transitioned_at",
                (d["skill_id"],),
            )
        # Source pattern (provenance).
        pattern = None
        if d.get("pattern_id"):
            pr = self.conn.execute(
                "SELECT pattern_id, pattern_type, description, frequency, "
                "ROUND(score,3) score, session_ids FROM patterns WHERE pattern_id=?",
                (d["pattern_id"],),
            ).fetchone()
            if pr:
                pattern = dict(pr)
                pattern["session_ids"] = _loads(pattern.get("session_ids"), [])
        # SKILL.md on disk, if present.
        skill_md = self._read_skill_md(d["skill_name"], d.get("staging_path"), d.get("install_path"))
        return scrub({
            "skill": {
                k: d.get(k) for k in (
                    "skill_id", "skill_name", "display_name", "state", "tier",
                    "score", "frequency", "novelty_score", "pinned", "version",
                    "source_type", "source_projects", "allowed_tools", "description",
                    "created_at", "promoted_at", "retired_at",
                )
            },
            "pattern": pattern,
            "transitions": transitions,
            "skill_md": skill_md,
        })

    @staticmethod
    def _read_skill_md(name: str, staging_path: Optional[str], install_path: Optional[str]) -> Optional[str]:
        roots = []
        for p in (staging_path, install_path):
            if p:
                roots.append(Path(p).expanduser())
        roots += [
            Path("~/.claude/mem2skills/staging").expanduser() / name / "SKILL.md",
            Path("~/.claude/skills").expanduser() / name / "SKILL.md",
        ]
        for r in roots:
            try:
                if r.is_file():
                    return r.read_text()[:8000]
            except OSError:
                continue
        return None

    # -- obsidian knowledge graph ----------------------------------------
    def obsidian_graph(self) -> dict:
        """Build the real Obsidian vault export in memory (nothing is written).

        Runs the same ``ObsidianVaultExporter`` that ``m2s obsidian sync``
        uses — including its redaction boundary — then summarizes the note
        graph for the UI. Cached: the corpus only changes when the pipeline
        re-runs.
        """
        if self._obsidian_cache is not None:
            return self._obsidian_cache
        try:
            from mem2skills.adapters.obsidian import ObsidianVaultExporter
            from mem2skills.privacy.redactor import Redactor
        except Exception:  # pragma: no cover - partial installs
            return _empty_obsidian("mem2skills not importable")
        try:
            notes = ObsidianVaultExporter(self.conn, Redactor()).build_notes()
            self._obsidian_cache = scrub(_summarize_notes(notes))
        except sqlite3.Error as e:
            return _empty_obsidian(f"database predates the export tables ({e})")
        return self._obsidian_cache

    # -- lifecycle ------------------------------------------------------
    def lifecycle(self) -> dict:
        transitions = []
        if self._has("skill_transitions"):
            transitions = self._rows(
                """
                SELECT t.from_state, t.to_state, t.from_tier, t.to_tier, t.reason,
                       t.transitioned_at, s.skill_name
                FROM skill_transitions t
                LEFT JOIN skills s ON t.skill_id = s.skill_id
                ORDER BY t.transitioned_at DESC LIMIT 60
                """
            )
        edges = {}
        if self._has("skill_transitions"):
            for r in self._rows(
                "SELECT from_state||' → '||to_state e, COUNT(*) c "
                "FROM skill_transitions GROUP BY e ORDER BY c DESC"
            ):
                edges[r["e"]] = r["c"]
        merges = []
        if self._has("skill_merge_proposals"):
            merges = self._rows(
                """
                SELECT mp.similarity, mp.status,
                       sa.skill_name AS name_a, sb.skill_name AS name_b
                FROM skill_merge_proposals mp
                LEFT JOIN skills sa ON mp.skill_a_id = sa.skill_id
                LEFT JOIN skills sb ON mp.skill_b_id = sb.skill_id
                ORDER BY mp.similarity DESC LIMIT 30
                """
            )
        return scrub({
            "transitions": transitions,
            "transition_edges": edges,
            "merge_proposals": merges,
        })


# ---------------------------------------------------------------------------
# Snapshot backend (fresh-clone fallback)
# ---------------------------------------------------------------------------

class Snapshot:
    kind = "snapshot"

    def __init__(self, data: dict):
        self.data = data

    def overview(self) -> dict:
        return self.data["overview"]

    def sessions(self, limit: int = 40) -> list[dict]:
        return self.data["sessions"][:limit]

    def episodes(self, limit: int = 30) -> list[dict]:
        return self.data["episodes"][:limit]

    def episode_detail(self, episode_id: str) -> Optional[dict]:
        return self.data.get("episode_details", {}).get(episode_id)

    def patterns(self, limit: int = 60) -> list[dict]:
        return self.data["patterns"][:limit]

    def skills(self, limit: int = 300) -> list[dict]:
        return self.data["skills"][:limit]

    def skill_detail(self, skill_id: str) -> Optional[dict]:
        return self.data.get("skill_details", {}).get(skill_id)

    def lifecycle(self) -> dict:
        return self.data["lifecycle"]

    def obsidian_graph(self) -> dict:
        return self.data.get("obsidian") or _empty_obsidian(
            "snapshot predates the Obsidian export — run against a live DB"
        )


@lru_cache(maxsize=1)
def get_source() -> Any:
    """Return the active data source, with metadata about which backend won."""
    db_path = _discover_db()
    if db_path is not None:
        try:
            src = LiveDB(db_path)
            # Touch the DB so a corrupt/locked file falls through to snapshot.
            src.conn.execute("SELECT COUNT(*) FROM sessions")
            src.origin = str(scrub(str(db_path)))
            return src
        except sqlite3.Error:
            pass
    data = json.loads(SNAPSHOT_PATH.read_text()) if SNAPSHOT_PATH.exists() else _empty_snapshot()
    src = Snapshot(data)
    src.origin = "bundled sample snapshot"
    return src


def _empty_snapshot() -> dict:
    return {
        "overview": {"counts": {}, "skills_by_state": {}, "pattern_types": [],
                     "top_tools": [], "episodes_by_signal": [], "projects": []},
        "sessions": [], "episodes": [], "patterns": [], "skills": [],
        "lifecycle": {"transitions": [], "transition_edges": {}, "merge_proposals": []},
        "episode_details": {}, "skill_details": {},
    }
