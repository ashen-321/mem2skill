"""Tests for the SkillSynthesizer."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from mem2skills.core.synthesizer import SkillSynthesizer


def _insert_pattern(conn, pattern_id, pattern_type="tool_sequence",
                    description="Tool sequence: Read → Agent → Edit",
                    tool_sequence="Read|Agent|Edit", score=0.75, frequency=5,
                    context_tags="proj-a|proj-b", metadata=None,
                    source_type=None):
    """Helper to insert a pattern row."""
    conn.execute(
        """
        INSERT INTO patterns
            (pattern_id, pattern_type, description, tool_sequence,
             context_tags, frequency, score, first_seen, last_seen, created_at,
             metadata, source_type)
        VALUES (?, ?, ?, ?, ?, ?, ?, '2025-01-01', '2025-03-01', '2025-01-01',
                ?, ?)
        """,
        (pattern_id, pattern_type, description, tool_sequence, context_tags,
         frequency, score, metadata, source_type),
    )
    conn.commit()


@pytest.fixture
def synth(test_config, db_conn):
    """Create a SkillSynthesizer wired to temp paths."""
    return SkillSynthesizer(
        db_path=test_config.get("paths.database"),
        staging_dir=test_config.get("paths.staging"),
        skills_dir=test_config.get("paths.claude_skills"),
        config=test_config,
    )


# ---------------------------------------------------------------
# _generate_skill_name
# ---------------------------------------------------------------

class TestGenerateSkillName:
    def test_tool_sequence_with_distinctive_tool(self, synth):
        pattern = {"pattern_type": "tool_sequence", "tool_sequence": "Read|Agent|Edit"}
        assert synth._generate_skill_name(pattern) == "agent-workflow"

    def test_tool_sequence_all_basic(self, synth):
        pattern = {"pattern_type": "tool_sequence", "tool_sequence": "Read|Grep|Edit"}
        # Falls back to joining names since no distinctive tools
        assert synth._generate_skill_name(pattern) == "read-grep-edit"

    def test_error_recovery_with_type(self, synth):
        pattern = {"pattern_type": "error_recovery", "tool_sequence": "Bash|Read|Edit",
                   "metadata": '{"error_type": "test-failure"}'}
        assert synth._generate_skill_name(pattern) == "test-failure-bash-recovery"

    def test_error_recovery_unknown_type(self, synth):
        pattern = {"pattern_type": "error_recovery", "tool_sequence": "Bash|Read|Edit"}
        assert synth._generate_skill_name(pattern) == "bash-error-recovery"

    def test_truncation(self, synth):
        pattern = {"pattern_type": "tool_sequence",
                   "tool_sequence": "Read|Agent|Edit|Bash|WebFetch|Read|NotebookEdit"}
        name = synth._generate_skill_name(pattern)
        assert len(name) <= 30

    def test_empty_tool_sequence(self, synth):
        pattern = {"pattern_type": "tool_sequence", "tool_sequence": ""}
        assert synth._generate_skill_name(pattern) == "unknown-sequence"


# ---------------------------------------------------------------
# synthesize
# ---------------------------------------------------------------

class TestSynthesize:
    def test_creates_staging_files(self, synth, db_conn, test_config):
        _insert_pattern(db_conn, "pat-001", score=0.5)
        stats = synth.synthesize()

        staging = test_config.get("paths.staging")
        skill_dirs = list(staging.iterdir())
        assert len(skill_dirs) == 1
        assert (skill_dirs[0] / "SKILL.md").exists()
        assert stats["created"] == 1

    def test_registers_in_db(self, synth, db_conn, test_config):
        _insert_pattern(db_conn, "pat-002", score=0.5)
        synth.synthesize()

        row = db_conn.execute(
            "SELECT skill_name, state, pattern_id FROM skills WHERE pattern_id = 'pat-002'"
        ).fetchone()
        assert row is not None
        assert row[1] == "staged"

    def test_registration_logged_as_transition(self, synth, db_conn):
        _insert_pattern(db_conn, "pat-002b", score=0.5)
        synth.synthesize()

        skill_id = db_conn.execute(
            "SELECT skill_id FROM skills WHERE pattern_id = 'pat-002b'"
        ).fetchone()[0]
        row = db_conn.execute(
            "SELECT from_state, to_state, to_tier, reason FROM skill_transitions "
            "WHERE skill_id = ?",
            (skill_id,),
        ).fetchone()
        assert row is not None
        assert (row[0], row[1], row[2]) == ("new", "staged", "fresh")
        assert "tool_sequence" in row[3]

    def test_auto_promote_high_score(self, synth, db_conn, test_config):
        # Auto-promotion is opt-in (off by default); enable for this test.
        synth.auto_promote_enabled = True
        _insert_pattern(db_conn, "pat-003", score=0.85)
        stats = synth.synthesize()

        assert stats["auto_promoted"] == 1

        # Check DB state is active
        row = db_conn.execute(
            "SELECT state, install_path FROM skills WHERE pattern_id = 'pat-003'"
        ).fetchone()
        assert row[0] == "active"
        assert row[1] is not None

        # Check file exists in skills dir
        skills_dir = test_config.get("paths.claude_skills")
        installed = list(skills_dir.rglob("SKILL.md"))
        assert len(installed) == 1

    def test_skip_existing_skills(self, synth, db_conn, test_config):
        _insert_pattern(db_conn, "pat-004", score=0.6)

        # First run creates the skill
        stats1 = synth.synthesize()
        assert stats1["created"] == 1

        # Second run skips it (already has a skill)
        stats2 = synth.synthesize()
        assert stats2["created"] == 0

    def test_name_collision_gets_unique_staging_name(self, synth, db_conn, test_config):
        meta = json.dumps({"error_type": "test-failure", "success_rate": 1.0})
        _insert_pattern(
            db_conn,
            "abcd1111",
            pattern_type="error_recovery",
            description="test-failure recovery: Bash -> Read -> Edit",
            tool_sequence="Bash|Read|Edit",
            metadata=meta,
            score=0.8,
        )
        _insert_pattern(
            db_conn,
            "abcd2222",
            pattern_type="error_recovery",
            description="test-failure recovery: Bash -> Read -> Grep -> Edit",
            tool_sequence="Bash|Read|Grep|Edit",
            metadata=meta,
            score=0.8,
        )

        stats = synth.synthesize()

        assert stats["created"] == 2
        rows = db_conn.execute("SELECT skill_name FROM skills ORDER BY skill_name").fetchall()
        names = [row[0] for row in rows]
        assert len(names) == len(set(names)) == 2
        assert all((test_config.get("paths.staging") / name / "SKILL.md").exists() for name in names)

    def test_min_score_filter(self, synth, db_conn):
        _insert_pattern(db_conn, "pat-low", score=0.2)
        _insert_pattern(db_conn, "pat-high", score=0.8)
        stats = synth.synthesize(min_score=0.5)
        assert stats["created"] == 1

    def test_error_recovery_template(self, synth, db_conn, test_config):
        _insert_pattern(
            db_conn, "pat-err",
            pattern_type="error_recovery",
            description="Error recovery: Bash error → Read → Edit",
            tool_sequence="Bash|Read|Edit",
            score=0.6,
            metadata='{"error_type": "test-failure"}',
        )
        stats = synth.synthesize()
        assert stats["created"] == 1

        staging = test_config.get("paths.staging")
        # Find the skill dir (should contain 'recovery')
        skill_dirs = list(staging.iterdir())
        content = (skill_dirs[0] / "SKILL.md").read_text()
        assert "Diagnostic Reasoning" in content
        assert "Recovery Process" in content
        assert "Self-Learning" in content

    def test_low_value_stored_patterns_skipped(self, synth, db_conn, test_config):
        """Legacy DB rows that predate the analyzer's value gates (trivial
        commands, same-project co-edits) must never mint skills."""
        _insert_pattern(
            db_conn, "pat-triv-cmd",
            pattern_type="command_pattern",
            description="Command pattern: ls",
            tool_sequence="ls",
            score=0.82,
            metadata='{"command": "ls"}',
        )
        _insert_pattern(
            db_conn, "pat-git-status",
            pattern_type="command_pattern",
            description="Command pattern: git status",
            tool_sequence="git status",
            score=0.8,
            metadata='{"command": "git status"}',
        )
        _insert_pattern(
            db_conn, "pat-same-proj-fa",
            pattern_type="file_association",
            description="File association: /a/x.py <-> /a/y.py",
            tool_sequence="/a/x.py|/a/y.py",
            score=0.7,
            metadata='{"file_a": "/a/x.py", "file_b": "/a/y.py", "projects": ["proj-a"]}',
        )
        stats = synth.synthesize()

        assert stats["created"] == 0
        assert stats["skipped"] == 3
        staging = test_config.get("paths.staging")
        assert not any(staging.rglob("SKILL.md"))

    def test_high_value_command_pattern_still_minted(self, synth, db_conn):
        _insert_pattern(
            db_conn, "pat-pytest",
            pattern_type="command_pattern",
            description="Command pattern: pytest",
            tool_sequence="pytest",
            score=0.8,
            metadata='{"command": "pytest"}',
        )
        stats = synth.synthesize()
        assert stats["created"] == 1


# ---------------------------------------------------------------
# promote
# ---------------------------------------------------------------

class TestPromote:
    def test_installs_to_skills_dir(self, synth, db_conn, test_config):
        # Create a staged skill first
        _insert_pattern(db_conn, "pat-005", score=0.5)
        synth.synthesize()

        # Get the skill name from DB
        row = db_conn.execute(
            "SELECT skill_name FROM skills WHERE pattern_id = 'pat-005'"
        ).fetchone()
        skill_name = row[0]

        install_path = synth.promote(skill_name)
        assert Path(install_path).exists()

        # DB should reflect active state
        row = db_conn.execute(
            "SELECT state FROM skills WHERE skill_name = ?", (skill_name,)
        ).fetchone()
        assert row[0] == "active"

    def test_promotion_logged_as_transition(self, synth, db_conn):
        _insert_pattern(db_conn, "pat-005b", score=0.5)
        synth.synthesize()
        skill_id, skill_name = db_conn.execute(
            "SELECT skill_id, skill_name FROM skills WHERE pattern_id = 'pat-005b'"
        ).fetchone()

        synth.promote(skill_name)

        rows = db_conn.execute(
            "SELECT from_state, to_state, reason FROM skill_transitions "
            "WHERE skill_id = ? ORDER BY transition_id",
            (skill_id,),
        ).fetchall()
        assert [(r[0], r[1]) for r in rows] == [("new", "staged"), ("staged", "active")]
        assert "promoted" in rows[1][2]

    def test_promote_missing_skill_raises(self, synth):
        with pytest.raises(FileNotFoundError):
            synth.promote("nonexistent-skill")

    def test_promote_already_active_raises(self, synth, db_conn, test_config):
        synth.auto_promote_enabled = True  # opt in for this test
        _insert_pattern(db_conn, "pat-006", score=0.85)
        synth.synthesize()  # auto-promotes

        row = db_conn.execute(
            "SELECT skill_name FROM skills WHERE pattern_id = 'pat-006'"
        ).fetchone()
        skill_name = row[0]

        with pytest.raises(ValueError, match="not staged"):
            synth.promote(skill_name)


# ---------------------------------------------------------------
# _route_preferences_to_memory
# ---------------------------------------------------------------

class TestRoutePreferencesToMemory:
    def test_preference_signal_routed_not_synthesized(self, synth, db_conn, test_config):
        """preference_signal patterns should be routed to memory, not skills."""
        # Create a project directory so routing has somewhere to write
        projects_dir = test_config.get("paths.claude_projects")
        (projects_dir / "proj-a").mkdir(parents=True, exist_ok=True)

        _insert_pattern(
            db_conn, "pat-pref-001",
            pattern_type="preference_signal",
            description="User prefers tabs over spaces",
            tool_sequence="tabs-over-spaces",
            score=0.6,
            context_tags="proj-a",
        )
        stats = synth.synthesize()
        assert stats["preferences_routed"] == 1
        assert stats["created"] == 0

    def test_preference_writes_to_memory_file(self, synth, db_conn, test_config):
        """Preference routing should create memory/preferences-m2s.md."""
        projects_dir = test_config.get("paths.claude_projects")
        proj_dir = projects_dir / "proj-a"
        proj_dir.mkdir(parents=True, exist_ok=True)

        _insert_pattern(
            db_conn, "pat-pref-002",
            pattern_type="preference_signal",
            description="Prefers concise comments",
            tool_sequence="concise-comments",
            score=0.7,
            context_tags="proj-a",
        )
        synth.synthesize()

        pref_file = proj_dir / "memory" / "preferences-m2s.md"
        assert pref_file.exists()
        content = pref_file.read_text()
        assert "Prefers concise comments" in content
        assert "Auto-detected Preferences" in content

    def test_preference_writes_memory_md_reference(self, synth, db_conn, test_config):
        """Preference routing should add a reference line to MEMORY.md."""
        projects_dir = test_config.get("paths.claude_projects")
        proj_dir = projects_dir / "proj-a"
        proj_dir.mkdir(parents=True, exist_ok=True)

        _insert_pattern(
            db_conn, "pat-pref-003",
            pattern_type="preference_signal",
            description="Likes type hints",
            tool_sequence="type-hints",
            score=0.5,
            context_tags="proj-a",
        )
        synth.synthesize()

        memory_md = proj_dir / "MEMORY.md"
        assert memory_md.exists()
        content = memory_md.read_text()
        assert "preferences-m2s" in content

    def test_preference_skips_missing_project_dir(self, synth, db_conn, test_config):
        """Preference routing should skip projects that don't exist on disk."""
        _insert_pattern(
            db_conn, "pat-pref-004",
            pattern_type="preference_signal",
            description="Likes dark mode",
            tool_sequence="dark-mode",
            score=0.5,
            context_tags="nonexistent-project",
        )
        stats = synth.synthesize()
        assert stats["preferences_routed"] == 1
        assert stats["errors"] == 0

    def test_preference_no_projects_skips(self, synth, db_conn, test_config):
        """Preference with no context_tags should be routed but not write files."""
        _insert_pattern(
            db_conn, "pat-pref-005",
            pattern_type="preference_signal",
            description="Likes something",
            tool_sequence="something",
            score=0.5,
            context_tags="",
        )
        stats = synth.synthesize()
        assert stats["preferences_routed"] == 1


# ---------------------------------------------------------------
# _generate_process_code (semantic skill id prefixes)
# ---------------------------------------------------------------

class TestGenerateProcessCode:
    def test_tool_sequence_prefix(self, synth):
        pattern = {"pattern_type": "tool_sequence", "pattern_id": "abcd1234"}
        assert synth._generate_process_code(pattern) == "WF-ABCD"

    def test_error_recovery_prefix(self, synth):
        pattern = {"pattern_type": "error_recovery", "pattern_id": "ef561234"}
        assert synth._generate_process_code(pattern) == "ER-EF56"

    def test_file_association_prefix(self, synth):
        pattern = {"pattern_type": "file_association", "pattern_id": "fa991234"}
        assert synth._generate_process_code(pattern) == "FA-FA99"

    def test_command_pattern_prefix(self, synth):
        pattern = {"pattern_type": "command_pattern", "pattern_id": "cp771234"}
        assert synth._generate_process_code(pattern) == "CR-CP77"

    def test_preference_signal_prefix(self, synth):
        pattern = {"pattern_type": "preference_signal", "pattern_id": "ps881234"}
        assert synth._generate_process_code(pattern) == "PS-PS88"

    def test_unknown_type_prefix(self, synth):
        pattern = {"pattern_type": "something_else", "pattern_id": "xx001234"}
        assert synth._generate_process_code(pattern) == "SK-XX00"


# ---------------------------------------------------------------
# _classify_intent
# ---------------------------------------------------------------

class TestClassifyIntent:
    def test_mcp_integration(self, synth):
        assert synth._classify_intent(["mcp__github__list_issues"]) == "mcp-integration"

    def test_notebook_analysis(self, synth):
        assert synth._classify_intent(["NotebookEdit", "Read"]) == "notebook-analysis"

    def test_research_webfetch(self, synth):
        assert synth._classify_intent(["WebFetch", "Read"]) == "research-and-integration"

    def test_research_websearch(self, synth):
        assert synth._classify_intent(["WebSearch"]) == "research-and-integration"

    def test_parallel_task_orchestration(self, synth):
        assert synth._classify_intent(["Agent", "TaskCreate", "TaskGet"]) == "parallel-task-orchestration"

    def test_subagent_orchestration(self, synth):
        assert synth._classify_intent(["Agent", "Read"]) == "subagent-orchestration"

    def test_automated_workflow(self, synth):
        assert synth._classify_intent(["Read", "Edit"]) == "automated-workflow"


# ---------------------------------------------------------------
# _build_reasoning_guidelines (reasoning / guidelines)
# ---------------------------------------------------------------

class TestBuildReasoningGuidelines:
    def test_agent_guideline(self, synth):
        guidelines = synth._build_reasoning_guidelines(["Agent", "Read"], "subagent-orchestration")
        assert any("subagent" in g.lower() or "delegation" in g.lower() for g in guidelines)

    def test_web_guideline(self, synth):
        guidelines = synth._build_reasoning_guidelines(["WebFetch", "Read"], "research-and-integration")
        assert any("external" in g.lower() for g in guidelines)

    def test_parallel_orchestration_guideline(self, synth):
        guidelines = synth._build_reasoning_guidelines(["Agent", "TaskCreate"], "parallel-task-orchestration")
        assert any("parallel" in g.lower() or "dependencies" in g.lower() for g in guidelines)

    def test_always_has_base_guidelines(self, synth):
        guidelines = synth._build_reasoning_guidelines(["Read"], "automated-workflow")
        assert any("prerequisites" in g.lower() for g in guidelines)
        assert any("fails" in g.lower() or "diagnose" in g.lower() for g in guidelines)


# ---------------------------------------------------------------
# _compute_capabilities
# ---------------------------------------------------------------

class TestComputeCapabilities:
    def test_mcp_tool_adds_integration(self, synth):
        caps = synth._compute_capabilities(["mcp__github__search"])
        assert "integration" in caps

    def test_known_tool_adds_capability(self, synth):
        caps = synth._compute_capabilities(["Read"])
        assert "processing" in caps

    def test_always_has_reasoning_and_self_learning(self, synth):
        caps = synth._compute_capabilities(["Read"])
        assert "reasoning" in caps
        assert "self-learning" in caps


# ---------------------------------------------------------------
# _build_process_steps (MCP tool handling)
# ---------------------------------------------------------------

class TestBuildProcessSteps:
    def test_mcp_tool_step(self, synth):
        steps = synth._build_process_steps(["mcp__github__list_issues"])
        assert len(steps) == 1
        assert "github" in steps[0]["name"].lower()
        assert steps[0]["tool"] == "mcp__github__list_issues"

    def test_unknown_tool_fallback(self, synth):
        steps = synth._build_process_steps(["SomeFutureTool"])
        assert len(steps) == 1
        assert "SomeFutureTool" in steps[0]["name"]


# ---------------------------------------------------------------
# _build_trigger_conditions
# ---------------------------------------------------------------

class TestBuildTriggerConditions:
    def test_agent_trigger(self, synth):
        conds = synth._build_trigger_conditions(["Agent"], "subagent-orchestration", {"description": ""})
        assert any("delegation" in c.lower() or "subagent" in c.lower() for c in conds)

    def test_web_trigger(self, synth):
        conds = synth._build_trigger_conditions(["WebFetch"], "research", {"description": ""})
        assert any("retrieval" in c.lower() for c in conds)

    def test_notebook_trigger(self, synth):
        conds = synth._build_trigger_conditions(["NotebookEdit"], "notebook-analysis", {"description": ""})
        assert any("notebook" in c.lower() for c in conds)

    def test_mcp_trigger(self, synth):
        conds = synth._build_trigger_conditions(["mcp__slack__send"], "mcp-integration", {"description": ""})
        assert any("slack" in c.lower() for c in conds)

    def test_task_trigger(self, synth):
        conds = synth._build_trigger_conditions(["TaskCreate"], "parallel-task-orchestration", {"description": ""})
        assert any("parallel" in c.lower() for c in conds)

    def test_fallback_trigger_no_special_tools(self, synth):
        conds = synth._build_trigger_conditions(["Read"], "automated-workflow", {"description": ""})
        assert any("Read" in c for c in conds)

    def test_description_included(self, synth):
        conds = synth._build_trigger_conditions(["Read"], "automated-workflow", {"description": "My workflow"})
        assert any("My workflow" in c for c in conds)


# ---------------------------------------------------------------
# _build_verification_checks
# ---------------------------------------------------------------

class TestBuildVerificationChecks:
    def test_edit_check(self, synth):
        checks = synth._build_verification_checks(["Edit", "Read"])
        assert any("syntactically valid" in c.lower() for c in checks)

    def test_bash_check(self, synth):
        checks = synth._build_verification_checks(["Bash"])
        assert any("exit code" in c.lower() for c in checks)

    def test_agent_check(self, synth):
        checks = synth._build_verification_checks(["Agent"])
        assert any("subagent" in c.lower() for c in checks)


# ---------------------------------------------------------------
# _render_skill_md for different pattern types
# ---------------------------------------------------------------

class TestRenderSkillMd:
    def _make_pattern(self, **overrides):
        base = {
            "pattern_id": "test1234abcd",
            "pattern_type": "tool_sequence",
            "description": "A test pattern",
            "tool_sequence": "Read|Grep|Edit",
            "context_tags": "proj-a|proj-b",
            "frequency": 5,
            "score": 0.7,
            "metadata": None,
            "first_seen": "2025-01-01",
            "last_seen": "2025-03-01",
            "source_type": "session",
        }
        base.update(overrides)
        return base

    def test_command_reference_template(self, synth):
        pattern = self._make_pattern(
            pattern_type="command_pattern",
            tool_sequence="pytest",
            description="Command pattern: pytest",
            metadata=json.dumps({"commands": [["pytest -xvs", 3], ["pytest --co", 1]]}),
        )
        content = synth._render_skill_md("pytest-cmd", pattern)
        assert "pytest -xvs" in content
        assert "Commands" in content
        assert "Reasoning Guidelines" in content

    def test_command_reference_scalar_commands(self, synth):
        """Commands that are plain strings (not pairs) get count=1."""
        pattern = self._make_pattern(
            pattern_type="command_pattern",
            tool_sequence="npm",
            description="Command pattern: npm",
            metadata=json.dumps({"commands": ["npm install", "npm test"]}),
        )
        content = synth._render_skill_md("npm-cmd", pattern)
        assert "npm install" in content

    def test_file_association_template(self, synth):
        pattern = self._make_pattern(
            pattern_type="file_association",
            tool_sequence="/src/foo.py|/src/bar.py",
            description="File association: foo.py <-> bar.py",
            metadata=json.dumps({"files": ["/src/foo.py", "/src/bar.py"]}),
        )
        content = synth._render_skill_md("foo-bar-coedits", pattern)
        assert "Associated Files" in content
        assert "/src/foo.py" in content
        assert "Reasoning Guidelines" in content

    def test_tool_sequence_template(self, synth):
        pattern = self._make_pattern(
            pattern_type="tool_sequence",
            tool_sequence="Read|Agent|Edit",
            description="Tool sequence with Agent",
        )
        content = synth._render_skill_md("agent-workflow", pattern)
        assert "Process Steps" in content or "Trigger Conditions" in content
        assert "Verification" in content


# ---------------------------------------------------------------
# _generate_skill_name — additional pattern types
# ---------------------------------------------------------------

class TestGenerateSkillNameExtended:
    def test_file_association_name(self, synth):
        pattern = {"pattern_type": "file_association",
                   "tool_sequence": "/src/foo.py|/src/bar.py"}
        name = synth._generate_skill_name(pattern)
        assert "coedits" in name
        assert "foo" in name

    def test_file_association_empty(self, synth):
        pattern = {"pattern_type": "file_association", "tool_sequence": ""}
        name = synth._generate_skill_name(pattern)
        assert "coedits" in name

    def test_command_pattern_name(self, synth):
        pattern = {"pattern_type": "command_pattern", "tool_sequence": "pytest -xvs"}
        name = synth._generate_skill_name(pattern)
        assert name == "pytest-cmd"

    def test_command_pattern_empty(self, synth):
        pattern = {"pattern_type": "command_pattern", "tool_sequence": ""}
        name = synth._generate_skill_name(pattern)
        assert name == "unknown-cmd"

    def test_preference_signal_name(self, synth):
        pattern = {"pattern_type": "preference_signal", "tool_sequence": "tabs over spaces"}
        name = synth._generate_skill_name(pattern)
        assert "pref" in name
        assert "tabs" in name

    def test_preference_signal_empty(self, synth):
        pattern = {"pattern_type": "preference_signal", "tool_sequence": ""}
        name = synth._generate_skill_name(pattern)
        assert name == "unknown-pref"

    def test_error_recovery_no_tools(self, synth):
        pattern = {"pattern_type": "error_recovery", "tool_sequence": ""}
        name = synth._generate_skill_name(pattern)
        assert name == "unknown-error-recovery"


# ---------------------------------------------------------------
# Content truncation
# ---------------------------------------------------------------

class TestContentTruncation:
    def test_truncation_when_exceeding_max_chars(self, synth, db_conn, test_config):
        """Content exceeding max_description_chars should be truncated."""
        synth.max_description_chars = 1000  # below typical ~2600 char output
        _insert_pattern(db_conn, "pat-trunc", score=0.6)
        stats = synth.synthesize()
        assert stats["created"] == 1

        staging = test_config.get("paths.staging")
        skill_dirs = list(staging.iterdir())
        content = (skill_dirs[0] / "SKILL.md").read_text()
        # Truncation preserves YAML frontmatter; total should be <= limit
        # (or equal to frontmatter length if frontmatter alone exceeds limit)
        assert len(content) <= 1000 or content.endswith("---")

    def test_truncation_preserves_yaml_frontmatter(self):
        """Truncation should not cut inside YAML frontmatter."""
        from mem2skills.core.synthesizer import SkillSynthesizer
        content = "---\nname: test\n---\n## Section 1\nContent\n\n## Section 2\nMore content\n"
        result = SkillSynthesizer._truncate_skill_content(content, 40)
        # YAML frontmatter must be preserved intact
        assert result.startswith("---\nname: test\n---")


# ---------------------------------------------------------------
# Error handling in synthesize
# ---------------------------------------------------------------

class TestSynthesizeErrors:
    def test_bad_metadata_json_causes_error(self, synth, db_conn):
        """Invalid JSON in metadata should be handled gracefully."""
        _insert_pattern(
            db_conn, "pat-badjson",
            pattern_type="command_pattern",
            tool_sequence="pytest",
            description="Bad metadata",
            score=0.6,
            metadata="{invalid json!!!",
        )
        # The command_pattern template tries to get "commands" from metadata.
        # _get_metadata_field handles JSONDecodeError by returning default.
        # This should NOT cause an error in stats — it just gets empty commands.
        stats = synth.synthesize()
        assert stats["created"] == 1

    def test_get_metadata_field_bad_json(self, synth):
        """_get_metadata_field should return default for bad JSON."""
        pattern = {"metadata": "{not valid json"}
        result = synth._get_metadata_field(pattern, "key", "default_val")
        assert result == "default_val"

    def test_get_metadata_field_none(self, synth):
        """_get_metadata_field should return default for None metadata."""
        pattern = {"metadata": None}
        result = synth._get_metadata_field(pattern, "key", 42)
        assert result == 42


# ---------------------------------------------------------------
# _build_diagnostic_steps
# ---------------------------------------------------------------

class TestBuildDiagnosticSteps:
    def test_known_error_type_includes_hint(self, synth):
        steps = synth._build_diagnostic_steps("test-failure", "Bash")
        assert any("test" in s.lower() for s in steps)

    def test_unknown_error_type_no_hint(self, synth):
        steps = synth._build_diagnostic_steps("some-unknown-error", "Bash")
        # Should still have base steps but no diagnostic hint from the map
        assert len(steps) >= 3
        assert all("some-unknown-error" not in s for s in steps[3:])


# ---------------------------------------------------------------
# _parse_bash_scope
# ---------------------------------------------------------------

class TestParseBashScope:
    def test_module_command(self, synth):
        assert synth._parse_bash_scope("python -m pytest tests/") == "python -m pytest *"

    def test_module_command_two_parts(self, synth):
        result = synth._parse_bash_scope("npm run build")
        assert result == "npm run build *"

    def test_interpreter_returns_none(self, synth):
        assert synth._parse_bash_scope("python script.py") is None

    def test_simple_command(self, synth):
        assert synth._parse_bash_scope("ls -la") == "ls *"

    def test_empty_command(self, synth):
        assert synth._parse_bash_scope("") is None

    def test_docker_compose(self, synth):
        result = synth._parse_bash_scope("docker compose up -d")
        assert result == "docker compose up *"


# ---------------------------------------------------------------
# _get_bash_scope
# ---------------------------------------------------------------

class TestGetBashScope:
    def test_with_commands_metadata(self, synth):
        pattern = {"metadata": json.dumps({"commands": ["pytest -xvs", "ls"]})}
        scope = synth._get_bash_scope(pattern)
        assert scope == "pytest *"

    def test_no_commands(self, synth):
        pattern = {"metadata": json.dumps({})}
        assert synth._get_bash_scope(pattern) is None

    def test_commands_all_interpreters(self, synth):
        pattern = {"metadata": json.dumps({"commands": ["python foo.py", "node bar.js"]})}
        assert synth._get_bash_scope(pattern) is None


# ---------------------------------------------------------------
# _can_promote at cap
# ---------------------------------------------------------------

class TestCanPromoteAtCap:
    def test_at_cap_higher_score_can_promote(self, synth, db_conn, test_config):
        """When at max_active_skills, a higher score should still promote."""
        synth.auto_promote_enabled = True
        synth.max_active_skills = 1
        # Create one active skill first
        _insert_pattern(db_conn, "pat-active-1", score=0.86)
        synth.synthesize()  # auto-promotes

        with closing(sqlite3.connect(synth.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            result = synth._can_promote(conn, 0.95)
            assert result is True

    def test_at_cap_lower_score_cannot_promote(self, synth, db_conn, test_config):
        """When at max_active_skills, a lower score should not promote."""
        synth.auto_promote_enabled = True
        synth.max_active_skills = 1
        _insert_pattern(db_conn, "pat-active-2", score=0.90)
        synth.synthesize()  # auto-promotes

        with closing(sqlite3.connect(synth.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            result = synth._can_promote(conn, 0.50)
            assert result is False


# ---------------------------------------------------------------
# Custom template_dir in __init__ (line 171)
# ---------------------------------------------------------------

class TestCustomTemplateDir:
    def test_custom_template_dir(self, test_config, db_conn, temp_dir):
        """When synthesis.template_dir points to a valid dir, it's used."""
        custom_tpl = temp_dir / "custom_templates"
        custom_tpl.mkdir()
        # Copy a template so it works
        import shutil

        from mem2skills.core.synthesizer import _TEMPLATES_DIR
        for f in _TEMPLATES_DIR.iterdir():
            shutil.copy2(f, custom_tpl / f.name)

        test_config.set("synthesis.template_dir", str(custom_tpl))
        s = SkillSynthesizer(
            db_path=test_config.get("paths.database"),
            staging_dir=test_config.get("paths.staging"),
            skills_dir=test_config.get("paths.claude_skills"),
            config=test_config,
        )
        # The synthesizer should work with the custom template dir
        _insert_pattern(db_conn, "pat-custom-tpl", score=0.5)
        stats = s.synthesize()
        assert stats["created"] == 1


# ---------------------------------------------------------------
# promote edge case: skill not in DB
# ---------------------------------------------------------------

class TestPromoteEdgeCases:
    def test_promote_skill_not_in_db(self, synth, test_config):
        """Promoting a skill that exists on disk but not in DB raises ValueError."""
        skill_dir = test_config.get("paths.staging") / "ghost-skill"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("# Ghost")
        with pytest.raises(ValueError, match="not found in database"):
            synth.promote("ghost-skill")


# ---------------------------------------------------------------
# bitemporal validity (W6.1) + near-duplicate suppression (W5.5)
# ---------------------------------------------------------------

class TestValidFrom:
    @pytest.mark.unit
    def test_promotion_sets_valid_from(self, synth, db_conn):
        _insert_pattern(db_conn, "pat-valid-from", score=0.5)
        synth.synthesize()
        skill_name = db_conn.execute(
            "SELECT skill_name FROM skills WHERE pattern_id = 'pat-valid-from'"
        ).fetchone()[0]

        synth.promote(skill_name)

        valid_from, promoted_at = db_conn.execute(
            "SELECT valid_from, promoted_at FROM skills WHERE skill_name = ?",
            (skill_name,),
        ).fetchone()
        assert valid_from is not None
        assert valid_from == promoted_at


class TestNearDuplicateSuppression:
    def _seed_existing(self, db_conn, tool_sequence="Read|Agent|Edit"):
        _insert_pattern(db_conn, "pat-existing", tool_sequence=tool_sequence)
        db_conn.execute(
            """
            INSERT INTO skills (skill_id, skill_name, pattern_id, state, tier,
                                score, created_at)
            VALUES ('sk-existing', 'agent-workflow', 'pat-existing', 'staged',
                    'fresh', 0.75, '2025-01-01')
            """
        )
        db_conn.commit()

    @pytest.mark.unit
    def test_near_duplicate_candidate_is_rejected(self, synth, db_conn):
        self._seed_existing(db_conn)
        # Same tool set, different order → Jaccard 1.0 > threshold
        _insert_pattern(db_conn, "pat-dup", tool_sequence="Agent|Edit|Read")

        stats = synth.synthesize()

        assert db_conn.execute(
            "SELECT COUNT(*) FROM skills WHERE pattern_id = 'pat-dup'"
        ).fetchone()[0] == 0
        assert stats["created"] == 0
        assert stats["skipped"] >= 1

    @pytest.mark.unit
    def test_distinct_candidate_is_minted(self, synth, db_conn):
        self._seed_existing(db_conn)
        # Overlap of one tool out of five → Jaccard 0.2
        _insert_pattern(db_conn, "pat-distinct", tool_sequence="Read|WebFetch|Grep")

        stats = synth.synthesize()

        assert db_conn.execute(
            "SELECT COUNT(*) FROM skills WHERE pattern_id = 'pat-distinct'"
        ).fetchone()[0] == 1
        assert stats["created"] == 1

    @pytest.mark.unit
    def test_retired_skill_does_not_block_minting(self, synth, db_conn):
        self._seed_existing(db_conn)
        db_conn.execute("UPDATE skills SET state = 'retired' WHERE skill_id = 'sk-existing'")
        db_conn.commit()
        _insert_pattern(db_conn, "pat-dup2", tool_sequence="Agent|Edit|Read")

        stats = synth.synthesize()

        assert stats["created"] == 1
