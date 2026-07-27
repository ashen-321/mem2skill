"""Tests for the knowledge-graph assurance gate (KG1-KG5).

The audit is a pure function of the exported graph, so most cases here build the
graph by hand — that is the same object `m2s obsidian sync` writes, and it keeps
each check's failure mode separable. Two cases go through a real seeded database
instead, to prove the exporter feeds the audit what it needs and that verdicts
are stored idempotently.
"""

from __future__ import annotations

import sqlite3

import pytest

from mem2skills.adapters.obsidian import ObsidianVaultExporter, VaultGraph, VaultNote
from mem2skills.core import graph_audit
from mem2skills.privacy.redactor import Redactor

FOLDER = "mem2skills"


def _note(path: str, kind: str, body: str = "", **fm: object) -> VaultNote:
    return VaultNote(path, {"kind": kind, **fm}, body)


def _link(path: str) -> str:
    return f"- [[{path}]]"


def _graph(*notes: VaultNote) -> VaultGraph:
    """A graph whose node_paths are derived from the notes' own kinds."""
    node_paths = {}
    for note in notes:
        kind = note.frontmatter["kind"]
        if kind in ("skill", "pattern", "memory", "project"):
            node_paths[f"{kind}:{note.path.rsplit('/', 1)[-1]}"] = note.path
    return VaultGraph(notes=list(notes), node_paths=node_paths)


def _well_formed() -> list[VaultNote]:
    """A skill whose provenance is complete: skill -> pattern -> memory, + project."""
    return [
        _note(f"{FOLDER}/Skills/s1", "skill", _link(f"{FOLDER}/Patterns/p1") + "\n"
              + _link(f"{FOLDER}/Projects/projA"), state="staged"),
        _note(f"{FOLDER}/Patterns/p1", "pattern", _link(f"{FOLDER}/Memories/m1"),
              tool_sequence=["Bash", "WebFetch"]),
        _note(f"{FOLDER}/Memories/m1", "memory", "prefer ripgrep", entry_type="preference"),
        _note(f"{FOLDER}/Projects/projA", "project", "# projA"),
    ]


def _verdict(report: graph_audit.AuditReport, check_id: str, skill_id: str = "s1") -> str:
    return next(r.verdict for r in report.for_skill(skill_id) if r.check_id == check_id)


@pytest.mark.unit
class TestKG1Provenance:
    def test_complete_chain_passes(self):
        report = graph_audit.audit(_graph(*_well_formed()))
        assert _verdict(report, "KG1") == "pass"
        assert report.blocked == {}

    def test_missing_pattern_edge_fails(self):
        notes = _well_formed()
        notes[0] = _note(f"{FOLDER}/Skills/s1", "skill", _link(f"{FOLDER}/Projects/projA"),
                         state="staged")
        report = graph_audit.audit(_graph(*notes))
        assert _verdict(report, "KG1") == "fail"
        assert "not on record" in report.blocked["s1"]

    def test_pattern_without_memory_or_project_fails(self):
        notes = _well_formed()
        notes[0] = _note(f"{FOLDER}/Skills/s1", "skill", _link(f"{FOLDER}/Patterns/p1"),
                         state="staged")
        notes[1] = _note(f"{FOLDER}/Patterns/p1", "pattern", "no links")
        report = graph_audit.audit(_graph(*notes))
        assert _verdict(report, "KG1") == "fail"
        assert "cannot be audited" in report.blocked["s1"]

    def test_index_note_does_not_supply_provenance(self):
        """`Home` links to everything; routing through it must not satisfy KG1."""
        notes = [
            _note(f"{FOLDER}/Skills/s1", "skill", _link(f"{FOLDER}/Home"), state="staged"),
            _note(f"{FOLDER}/Home", "index",
                  _link(f"{FOLDER}/Patterns/p1") + "\n" + _link(f"{FOLDER}/Memories/m1")),
            _note(f"{FOLDER}/Patterns/p1", "pattern", _link(f"{FOLDER}/Memories/m1")),
            _note(f"{FOLDER}/Memories/m1", "memory", "x", entry_type="rule"),
        ]
        report = graph_audit.audit(_graph(*notes))
        assert _verdict(report, "KG1") == "fail"

    def test_retired_skills_are_not_audited(self):
        notes = _well_formed()
        notes[0].frontmatter["state"] = "retired"
        report = graph_audit.audit(_graph(*notes))
        assert report.for_skill("s1") == []
        assert report.summary["skills_audited"] == 0


@pytest.mark.unit
class TestKG2ResolvableEdges:
    def test_dangling_wikilink_fails(self):
        notes = _well_formed()
        notes[0].body += "\n" + _link(f"{FOLDER}/Patterns/deleted-pattern")
        report = graph_audit.audit(_graph(*notes))
        assert _verdict(report, "KG2") == "fail"
        assert "deleted-pattern" in report.blocked["s1"]

    def test_all_edges_resolve_passes(self):
        report = graph_audit.audit(_graph(*_well_formed()))
        assert _verdict(report, "KG2") == "pass"


@pytest.mark.unit
class TestKG3RuleContradiction:
    def _with_rule(self, content: str) -> graph_audit.AuditReport:
        notes = _well_formed()
        notes[2] = _note(f"{FOLDER}/Memories/m1", "memory", content, entry_type="rule")
        return graph_audit.audit(_graph(*notes))

    def test_prohibited_step_fails(self):
        report = self._with_rule("Never use `WebFetch` here; the proxy strips auth headers.")
        assert _verdict(report, "KG3") == "fail"
        assert "WebFetch" in report.blocked["s1"] or "webfetch" in report.blocked["s1"]

    def test_mention_without_a_prohibition_passes(self):
        report = self._with_rule("We use `WebFetch` for the changelog page.")
        assert _verdict(report, "KG3") == "pass"

    def test_prohibition_of_an_unused_tool_passes(self):
        report = self._with_rule("Never use `NotebookEdit` in this repo.")
        assert _verdict(report, "KG3") == "pass"

    def test_bare_word_must_match_a_declared_step_exactly(self):
        """`read` occurs in too much prose to carry a veto on substring alone."""
        notes = _well_formed()
        notes[1] = _note(f"{FOLDER}/Patterns/p1", "pattern",
                         "read the failing test, then bisect\n" + _link(f"{FOLDER}/Memories/m1"),
                         tool_sequence=["Bash"])
        notes[2] = _note(f"{FOLDER}/Memories/m1", "memory",
                         "Don't `read` the whole log file.", entry_type="rule")
        assert _verdict(graph_audit.audit(_graph(*notes)), "KG3") == "pass"

    def test_command_shaped_token_matches_pattern_prose(self):
        notes = _well_formed()
        notes[1] = _note(f"{FOLDER}/Patterns/p1", "pattern",
                         "runs `git push --force` after the rebase\n"
                         + _link(f"{FOLDER}/Memories/m1"))
        notes[2] = _note(f"{FOLDER}/Memories/m1", "memory",
                         "Never run `git push --force` on main.", entry_type="rule")
        assert _verdict(graph_audit.audit(_graph(*notes)), "KG3") == "fail"

    def test_non_rule_memory_cannot_veto(self):
        notes = _well_formed()
        notes[2] = _note(f"{FOLDER}/Memories/m1", "memory",
                         "Never use `WebFetch` here.", entry_type="preference")
        assert _verdict(graph_audit.audit(_graph(*notes)), "KG3") == "pass"


@pytest.mark.unit
class TestAdvisoryChecks:
    def test_kg4_counts_corroborating_projects(self):
        notes = _well_formed()
        notes[0].body += "\n" + _link(f"{FOLDER}/Projects/projB")
        notes.append(_note(f"{FOLDER}/Projects/projB", "project", "# projB"))
        report = graph_audit.audit(_graph(*notes))
        result = next(r for r in report.for_skill("s1") if r.check_id == "KG4")
        assert result.verdict == "advisory" and "2 project" in result.detail
        assert report.blocked == {}

    def test_kg5_flags_an_active_skill_pointing_at_a_retired_one(self):
        notes = _well_formed()
        notes[0].frontmatter["state"] = "active"
        notes[0].body += "\n" + _link(f"{FOLDER}/Skills/s2")
        notes.append(_note(f"{FOLDER}/Skills/s2", "skill", "", state="retired"))
        report = graph_audit.audit(_graph(*notes))
        corpus = next(r for r in report.results if r.check_id == "KG5")
        assert corpus.verdict == "fail" and corpus.blocking is False
        # Advisory: a corpus-level finding never blocks an individual promotion.
        assert report.blocked == {}

    def test_kg5_is_advisory_pass_when_lineage_is_monotone(self):
        report = graph_audit.audit(_graph(*_well_formed()))
        assert next(r for r in report.results if r.check_id == "KG5").verdict == "advisory"


@pytest.mark.unit
class TestSwitches:
    def test_disarmed_check_still_reports_but_does_not_block(self, test_config):
        test_config.set("learning.graph_gate.require_provenance", False)
        notes = _well_formed()
        notes[0] = _note(f"{FOLDER}/Skills/s1", "skill", _link(f"{FOLDER}/Patterns/p1"),
                         state="staged")
        notes[1] = _note(f"{FOLDER}/Patterns/p1", "pattern", "no links")
        report = graph_audit.audit(_graph(*notes), test_config)
        assert _verdict(report, "KG1") == "fail"
        assert report.blocked == {}
        assert report.summary["checks"]["KG1"]["fail"] == 1


def _seed(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO patterns (pattern_id, pattern_type, name, description, tool_sequence,"
        " frequency, score, status, first_seen, last_seen)"
        " VALUES ('p1', 'tool_sequence', 'flaky-fix', 'Tool sequence: Bash -> WebFetch',"
        " 'Bash|WebFetch', 3, 0.8, 'candidate', '2026-01-01', '2026-01-02')"
    )
    conn.execute(
        "INSERT INTO memory_entries (project_name, file_path, entry_type, content,"
        " content_hash, first_seen, last_seen, promoted_to_pattern_id)"
        " VALUES ('projA', '/tmp/MEMORY.md', 'rule', 'Never use `WebFetch` here.',"
        " 'h1', '2026-01-01', '2026-01-02', 'p1')"
    )
    conn.execute(
        "INSERT INTO skills (skill_id, skill_name, pattern_id, state, tier, score,"
        " frequency, description, source_projects)"
        " VALUES ('sk-1', 'flaky-fix-flow', 'p1', 'staged', 'fresh', 0.8, 3, 'd',"
        " '[\"projA\"]')"
    )
    conn.commit()


@pytest.mark.unit
class TestDatabaseBackedAudit:
    def test_exported_graph_carries_what_kg3_needs(self, db_conn):
        _seed(db_conn)
        report = graph_audit.audit_graph(db_conn, folder=FOLDER)

        assert report.summary["skills_audited"] == 1
        assert "sk-1" in report.blocked and "KG3" in report.blocked["sk-1"]
        # The declared steps reached the note as a typed property, not only prose.
        graph = ObsidianVaultExporter(db_conn, Redactor(), FOLDER).build_graph()
        pattern = graph.note_by_path(graph.node_paths["pattern:p1"])
        assert pattern.frontmatter["tool_sequence"] == ["Bash", "WebFetch"]

    def test_record_is_idempotent(self, db_conn):
        _seed(db_conn)
        report = graph_audit.audit_graph(db_conn, folder=FOLDER)
        assert graph_audit.record(db_conn, report) == len(report.results)
        graph_audit.record(db_conn, report)

        rows = db_conn.execute(
            "SELECT skill_id, check_id, COUNT(*) FROM graph_audits"
            " GROUP BY skill_id, check_id HAVING COUNT(*) > 1"
        ).fetchall()
        assert rows == []
        assert db_conn.execute("SELECT COUNT(*) FROM graph_audits").fetchone()[0] == \
            len(report.results)

    def test_verdicts_are_replaced_not_accumulated(self, db_conn):
        _seed(db_conn)
        graph_audit.record(db_conn, graph_audit.audit_graph(db_conn, folder=FOLDER))
        # Remove the prohibition; KG3 should flip from fail to pass in place.
        db_conn.execute("UPDATE memory_entries SET content = 'We use `WebFetch` here.'")
        db_conn.commit()
        graph_audit.record(db_conn, graph_audit.audit_graph(db_conn, folder=FOLDER))

        assert db_conn.execute(
            "SELECT verdict FROM graph_audits WHERE skill_id='sk-1' AND check_id='KG3'"
        ).fetchone()[0] == "pass"
