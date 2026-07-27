"""Structural validation of the skill registry, read off the knowledge graph.

Every other gate in the loop looks at one skill at a time and asks a statistical
question: is this pattern trivial (`skill_value`), did the rollout pass
(`verifier_rlvr`), does the Wilson bound clear the threshold (`evidence`). None of
them can see *structure* — that the pattern row a skill was derived from is gone,
that the provenance chain a human would walk is severed, or that the skill
contradicts a rule the user wrote down in their own memory files.

The knowledge graph can see exactly those, so it is used here as a second,
independent opinion on promotion:

    KG1  provenance connectivity   blocking
    KG2  resolvable edges          blocking
    KG3  rule contradiction        blocking
    KG4  corroboration breadth     advisory
    KG5  monotone retirement       advisory, corpus-level

Three properties shape the implementation:

* **It is a pure function of the exported graph.** `audit` takes a `VaultGraph`
  and reads nothing else. So the gate walks exactly the note set
  `m2s obsidian sync` writes and a human browses, and an export bug is a gate
  failure rather than an invisible divergence.
* **The index note is not an edge.** `mem2skills/Home` links to every note, so
  including it would put every node two hops from every other and make all five
  checks trivially pass. Traversal skips `kind: index`.
* **Verdicts replace, they do not accumulate.** `record` upserts on
  (skill, check), matching the idempotence rule the evidence aggregates follow.

Known limitation, by construction: notes are redacted on the way into the graph
(`ObsidianVaultExporter._clean`), so a token that redaction rewrites is invisible
to KG3. KG3 can therefore miss a contradiction; it cannot invent one.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from mem2skills.adapters.obsidian import ObsidianVaultExporter, VaultGraph
from mem2skills.privacy.redactor import Redactor

logger = logging.getLogger(__name__)

# Checks that can veto a promotion, and the config switch that arms each.
BLOCKING_CHECKS = {
    "KG1": "require_provenance",
    "KG2": "require_resolvable_links",
    "KG3": "rule_contradiction",
}

CHECK_TITLES = {
    "KG1": "provenance connectivity",
    "KG2": "resolvable edges",
    "KG3": "rule contradiction",
    "KG4": "corroboration breadth",
    "KG5": "monotone retirement lineage",
}

# States worth auditing: `staged` is what Promote reads, `active` is what recall
# renders. Retired skills are out of scope — nothing is decided about them.
AUDITED_STATES = ("staged", "active")

# A line that forbids something. Deliberately short: every term here is an
# explicit prohibition, so a rule has to be written as one to be enforced.
_PROHIBITION = re.compile(
    r"\b(never|don'?t|do not|must not|cannot|avoid|forbidden|no longer|refuse to)\b",
    re.IGNORECASE,
)

# `backticked` spans are how these memory files name the thing being forbidden.
_BACKTICKED = re.compile(r"`([^`\n]{3,80})`")


@dataclass
class CheckResult:
    """One check's verdict about one skill (or about the corpus, when skill_id is '')."""

    check_id: str
    skill_id: str
    verdict: str  # pass | fail | advisory
    blocking: bool
    detail: str = ""


@dataclass
class AuditReport:
    results: list[CheckResult] = field(default_factory=list)
    blocked: dict[str, str] = field(default_factory=dict)  # skill_id -> reason
    summary: dict[str, Any] = field(default_factory=dict)

    def failures(self) -> list[CheckResult]:
        return [r for r in self.results if r.verdict == "fail"]

    def for_skill(self, skill_id: str) -> list[CheckResult]:
        return [r for r in self.results if r.skill_id == skill_id]


def _graph_gate_config(config: Any) -> dict[str, bool]:
    """Read `learning.graph_gate`. A missing config arms every blocking check."""
    if config is None:
        return dict.fromkeys(BLOCKING_CHECKS.values(), True)
    return {
        switch: bool(config.get(f"learning.graph_gate.{switch}", True))
        for switch in BLOCKING_CHECKS.values()
    }


def _neighbours(graph: VaultGraph, path: str, nodes: set[str]) -> list[str]:
    """Resolved out-edges of `path`, excluding the index note on either end."""
    if graph.kind_of(path) == "index":
        return []
    return [t for t in graph.links_from(path)
            if t in nodes and graph.kind_of(t) != "index"]


def _action_tokens(graph: VaultGraph, pattern_paths: list[str]) -> tuple[set[str], str]:
    """What the skill actually does, as seen from its pattern notes.

    Returns the declared `tool_sequence` steps (exact-match candidates) and the
    concatenated pattern prose lowercased (substring candidates, which is how a
    command pattern's arguments become visible).
    """
    steps: set[str] = set()
    prose: list[str] = []
    for ppath in pattern_paths:
        note = graph.note_by_path(ppath)
        if note is None:
            continue
        declared = note.frontmatter.get("tool_sequence") or []
        if isinstance(declared, list):
            steps.update(str(s).strip().lower() for s in declared if str(s).strip())
        prose.append(note.body.lower())
    return steps, "\n".join(prose)


def _prohibited_tokens(body: str) -> list[tuple[str, str]]:
    """(token, quote) pairs for every backticked token on a prohibition line."""
    found: list[tuple[str, str]] = []
    for line in body.splitlines():
        if not _PROHIBITION.search(line):
            continue
        for match in _BACKTICKED.finditer(line):
            found.append((match.group(1).strip().lower(), line.strip()))
    return found


def _contradicts(token: str, steps: set[str], prose: str) -> bool:
    """Does a prohibited token name something this skill does?

    A bare word must match a declared step exactly. Substring matching against
    the pattern prose is allowed only for tokens that look like a command
    invocation (they contain a space, slash, dash or dot), because a bare word
    like `read` occurs in too much prose to carry a veto.
    """
    if token in steps:
        return True
    return bool(re.search(r"[\s/\-.]", token)) and token in prose


def audit(graph: VaultGraph, config: Any = None) -> AuditReport:
    """Run KG1-KG5 over the graph. Pure: no database access, no writes."""
    switches = _graph_gate_config(config)
    nodes = graph.paths()
    report = AuditReport()
    counts: Counter[str] = Counter()

    skill_nodes = {
        key.split(":", 1)[1]: path
        for key, path in graph.node_paths.items()
        if key.startswith("skill:")
    }

    def emit(check_id: str, skill_id: str, verdict: str, detail: str = "") -> None:
        switch = BLOCKING_CHECKS.get(check_id)
        blocking = bool(switch and switches.get(switch, True))
        report.results.append(CheckResult(check_id, skill_id, verdict, blocking, detail))
        counts[f"{check_id}_{verdict}"] += 1
        if verdict == "fail" and blocking and skill_id:
            report.blocked.setdefault(
                skill_id, f"{check_id} ({CHECK_TITLES[check_id]}): {detail}"
            )

    audited = 0
    for skill_id, path in sorted(skill_nodes.items()):
        note = graph.note_by_path(path)
        if note is None or note.frontmatter.get("state") not in AUDITED_STATES:
            continue
        audited += 1

        targets = graph.links_from(path)
        unresolved = [t for t in targets if t not in nodes]
        neighbours = _neighbours(graph, path, nodes)
        patterns = [n for n in neighbours if graph.kind_of(n) == "pattern"]
        projects = [n for n in neighbours if graph.kind_of(n) == "project"]

        # KG1 — the derivation has to be on record and it has to lead somewhere.
        if not patterns:
            emit("KG1", skill_id, "fail",
                 "no pattern edge: the derivation is not on record")
        else:
            memories = [m for p in patterns for m in _neighbours(graph, p, nodes)
                        if graph.kind_of(m) == "memory"]
            if memories or projects:
                emit("KG1", skill_id, "pass",
                     f"{len(patterns)} pattern, {len(memories)} memory, "
                     f"{len(projects)} project edges")
            else:
                emit("KG1", skill_id, "fail",
                     "pattern edge leads to no memory and no project: "
                     "the evidence behind this skill cannot be audited")

        # KG2 — a link that does not resolve is a severed provenance chain.
        if unresolved:
            emit("KG2", skill_id, "fail",
                 f"{len(unresolved)} unresolved link(s): {', '.join(sorted(unresolved)[:3])}")
        else:
            emit("KG2", skill_id, "pass", f"{len(targets)} edge(s) resolve")

        # KG3 — a rule the user wrote down beats a statistic we computed.
        steps, prose = _action_tokens(graph, patterns)
        rule_nodes = set()
        for hop1 in neighbours:
            for hop2 in _neighbours(graph, hop1, nodes):
                hop2_note = graph.note_by_path(hop2)
                if hop2_note is not None and hop2_note.frontmatter.get("entry_type") == "rule":
                    rule_nodes.add(hop2)
        contradiction: tuple[str, str, str] | None = None
        for rule_path in sorted(rule_nodes):
            rule_note = graph.note_by_path(rule_path)
            if rule_note is None:
                continue
            for token, quote in _prohibited_tokens(rule_note.body):
                if _contradicts(token, steps, prose):
                    contradiction = (rule_path, token, quote)
                    break
            if contradiction:
                break
        if contradiction:
            rule_path, token, quote = contradiction
            emit("KG3", skill_id, "fail",
                 f"'{token}' is prohibited by {rule_path}: \"{quote[:160]}\"")
        else:
            emit("KG3", skill_id, "pass",
                 f"{len(rule_nodes)} rule memor{'y' if len(rule_nodes) == 1 else 'ies'} "
                 "in scope, none contradicted")

        # KG4 — cross-project support, which no per-session statistic can see.
        emit("KG4", skill_id, "advisory",
             f"{len(projects)} project(s) corroborate this skill")

    # KG5 — corpus-level: retirement is supposed to be monotone, so nothing that
    # is live should point at something that is not.
    stale: list[str] = []
    for path in sorted(skill_nodes.values()):
        note = graph.note_by_path(path)
        if note is None or note.frontmatter.get("state") != "active":
            continue
        for target in _neighbours(graph, path, nodes):
            tnote = graph.note_by_path(target)
            if tnote is not None and tnote.frontmatter.get("kind") == "skill" \
                    and tnote.frontmatter.get("state") == "retired":
                stale.append(f"{path} -> {target}")
    emit("KG5", "", "fail" if stale else "advisory",
         f"{len(stale)} active->retired edge(s): {', '.join(stale[:3])}" if stale
         else "no active skill links to a retired one")

    report.summary = {
        "notes": len(graph.notes),
        "skills_audited": audited,
        "blocked": len(report.blocked),
        "checks": {
            check_id: {
                "title": CHECK_TITLES[check_id],
                "blocking": check_id in BLOCKING_CHECKS,
                "pass": counts[f"{check_id}_pass"],
                "fail": counts[f"{check_id}_fail"],
                "advisory": counts[f"{check_id}_advisory"],
            }
            for check_id in sorted(CHECK_TITLES)
        },
    }
    return report


def audit_graph(conn: sqlite3.Connection, *, folder: str = "mem2skills",
                config: Any = None) -> AuditReport:
    """Build the graph this database would export, then audit it."""
    graph = ObsidianVaultExporter(conn, Redactor(), folder).build_graph()
    return audit(graph, config)


def record(conn: sqlite3.Connection, report: AuditReport) -> int:
    """Persist verdicts, one row per (skill, check). Re-running replaces them."""
    if not _has_graph_audits(conn):
        logger.warning("database predates schema v7; graph audit not recorded")
        return 0
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    for result in report.results:
        conn.execute(
            """
            INSERT INTO graph_audits (run_at, skill_id, check_id, verdict, blocking, detail)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT (skill_id, check_id) DO UPDATE SET
                run_at = excluded.run_at,
                verdict = excluded.verdict,
                blocking = excluded.blocking,
                detail = excluded.detail
            """,
            (now, result.skill_id, result.check_id, result.verdict,
             int(result.blocking), result.detail),
        )
    conn.commit()
    return len(report.results)


def _has_graph_audits(conn: sqlite3.Connection) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='graph_audits'"
    ).fetchone() is not None
