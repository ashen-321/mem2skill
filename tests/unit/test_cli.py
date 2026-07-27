"""Tests for CLI commands."""

import json
import sqlite3

import pytest
import yaml
from click.testing import CliRunner

from mem2skills.cli import cli
from mem2skills.core.skill_ir import Procedure, Provenance, SkillIR, Verification
from mem2skills.db.schema import init_database


@pytest.fixture
def runner():
    return CliRunner()


@pytest.fixture
def cli_env(temp_dir):
    """Set up a temp directory with config file and initialized database."""
    # Create directories
    (temp_dir / "staging").mkdir()
    (temp_dir / "archive").mkdir()
    (temp_dir / "projects").mkdir()
    (temp_dir / "skills").mkdir()

    # Write config YAML pointing at temp paths
    config_data = {
        "paths": {
            "claude_projects": str(temp_dir / "projects"),
            "claude_skills": str(temp_dir / "skills"),
            "mem2skills_root": str(temp_dir),
            "database": str(temp_dir / "mem2skills.db"),
            "staging": str(temp_dir / "staging"),
            "archive": str(temp_dir / "archive"),
        },
        "extraction": {"incremental": True, "batch_size": 100},
        "analysis": {"min_frequency": 2, "min_score": 0.3},
        "synthesis": {"auto_promote_threshold": 0.85, "max_active_skills": 20},
        "lifecycle": {
            "fresh_days": 30, "aging_days": 90, "stale_days": 180,
            "merge_similarity_threshold": 0.8, "auto_retire": True, "auto_merge": True,
        },
    }
    config_path = temp_dir / "config.yaml"
    config_path.write_text(yaml.dump(config_data))

    # Initialize database
    db_path = temp_dir / "mem2skills.db"
    conn = init_database(db_path)
    conn.close()

    return temp_dir, config_path


def test_version(runner):
    """Test --version flag."""
    result = runner.invoke(cli, ["--version"])
    assert result.exit_code == 0
    assert "mem2skills" in result.output


def test_init(runner, temp_dir):
    """Test init command creates directories and database."""
    config_data = {
        "paths": {
            "mem2skills_root": str(temp_dir / "m2s_root"),
            "database": str(temp_dir / "m2s_root" / "mem2skills.db"),
            "staging": str(temp_dir / "m2s_root" / "staging"),
            "archive": str(temp_dir / "m2s_root" / "archive"),
        },
    }
    config_path = temp_dir / "init_config.yaml"
    config_path.write_text(yaml.dump(config_data))

    result = runner.invoke(cli, ["--config", str(config_path), "init"])
    assert result.exit_code == 0
    assert "initialized" in result.output.lower()
    assert (temp_dir / "m2s_root" / "mem2skills.db").exists()


def test_extract_empty_projects(runner, cli_env):
    """Test extract with empty projects directory."""
    temp_dir, config_path = cli_env
    result = runner.invoke(cli, ["--config", str(config_path), "extract"])
    assert result.exit_code == 0
    assert "Processed 0 sessions" in result.output


def test_analyze_no_patterns(runner, cli_env):
    """Test analyze with no data returns gracefully."""
    temp_dir, config_path = cli_env
    result = runner.invoke(cli, ["--config", str(config_path), "analyze"])
    assert result.exit_code == 0
    assert "No patterns" in result.output or "0 patterns" in result.output.lower()


def test_synthesize_empty(runner, cli_env):
    """Test synthesize with no patterns."""
    temp_dir, config_path = cli_env
    result = runner.invoke(cli, ["--config", str(config_path), "synthesize"])
    assert result.exit_code == 0
    assert "Created 0 skills" in result.output


def test_status(runner, cli_env):
    """Test status shows stats."""
    temp_dir, config_path = cli_env
    result = runner.invoke(cli, ["--config", str(config_path), "status"])
    assert result.exit_code == 0
    assert "Sessions processed:" in result.output
    assert "Patterns discovered:" in result.output


def test_list_empty(runner, cli_env):
    """Test list with no skills."""
    temp_dir, config_path = cli_env
    result = runner.invoke(cli, ["--config", str(config_path), "list"])
    assert result.exit_code == 0
    assert "No skills found" in result.output


def test_review_empty(runner, cli_env):
    """Test review with no staged skills."""
    temp_dir, config_path = cli_env
    result = runner.invoke(cli, ["--config", str(config_path), "review"])
    assert result.exit_code == 0
    assert "No staged skills" in result.output


def _failed_ir() -> SkillIR:
    return SkillIR(
        name="failed-skill",
        description="A failed skill.",
        procedure=Procedure(steps=[{"tool": "Bash", "args": {"command": "false"}}]),
        provenance=Provenance(source_episodes=["e1"], induction_method="anti-unification"),
        verification=Verification(rlvr_pass_rate=0.0, generalization_gap=0.0),
    )


def test_curate_ir_dir_rejects_failed_rlvr(runner, cli_env):
    temp_dir, config_path = cli_env
    ir_dir = temp_dir / "ir"
    out_dir = temp_dir / "active"
    ir_dir.mkdir()
    (ir_dir / "failed-skill.yaml").write_text(_failed_ir().to_yaml())

    result = runner.invoke(
        cli,
        ["--config", str(config_path), "curate", "--ir-dir", str(ir_dir), "--out", str(out_dir)],
    )

    assert result.exit_code == 0
    assert "No IRs passed RLVR" in result.output
    assert not out_dir.exists()


def test_compile_skips_failed_verified_ir(runner, cli_env):
    temp_dir, config_path = cli_env
    ir_dir = temp_dir / "ir"
    out_dir = temp_dir / "compiled"
    ir_dir.mkdir()
    (ir_dir / "failed-skill.yaml").write_text(_failed_ir().to_yaml())

    result = runner.invoke(
        cli,
        [
            "--config", str(config_path), "compile",
            "--ir-dir", str(ir_dir),
            "--out", str(out_dir),
            "--framework", "claude_code",
        ],
    )

    assert result.exit_code == 0
    assert "Compiled 0 artefacts" in result.output
    assert "Skipped 1 IRs" in result.output


def test_config_show(runner, cli_env):
    """Test config --show displays config."""
    temp_dir, config_path = cli_env
    result = runner.invoke(cli, ["--config", str(config_path), "config", "--show"])
    assert result.exit_code == 0
    assert "paths" in result.output


def test_promote_not_found(runner, cli_env):
    """Test promote with nonexistent skill."""
    temp_dir, config_path = cli_env
    result = runner.invoke(cli, ["--config", str(config_path), "promote", "nonexistent"])
    assert result.exit_code != 0


def test_retire_not_found(runner, cli_env):
    """Test retire with nonexistent skill."""
    temp_dir, config_path = cli_env
    result = runner.invoke(cli, ["--config", str(config_path), "retire", "nonexistent"])
    assert result.exit_code != 0


def test_pin_not_found(runner, cli_env):
    """Test pin with nonexistent skill."""
    temp_dir, config_path = cli_env
    result = runner.invoke(cli, ["--config", str(config_path), "pin", "nonexistent"])
    assert result.exit_code != 0


def test_unpin_not_found(runner, cli_env):
    """Test unpin with nonexistent skill."""
    temp_dir, config_path = cli_env
    result = runner.invoke(cli, ["--config", str(config_path), "unpin", "nonexistent"])
    assert result.exit_code != 0


def test_diff_no_staged(runner, cli_env):
    """Test diff with no staged skill."""
    temp_dir, config_path = cli_env
    result = runner.invoke(cli, ["--config", str(config_path), "diff", "nonexistent"])
    assert result.exit_code != 0


def test_update_empty(runner, cli_env):
    """Test update with no skills."""
    temp_dir, config_path = cli_env
    result = runner.invoke(cli, ["--config", str(config_path), "update"])
    assert result.exit_code == 0
    assert "User edits detected:" in result.output


def test_run_dry_run(runner, cli_env):
    """Test run --dry-run executes extract and analyze only."""
    temp_dir, config_path = cli_env
    result = runner.invoke(cli, ["--config", str(config_path), "run", "--dry-run"])
    assert result.exit_code == 0
    assert "Dry run complete" in result.output


def test_export_not_implemented(runner, cli_env):
    """Test export shows not-implemented message."""
    temp_dir, config_path = cli_env
    result = runner.invoke(cli, ["--config", str(config_path), "export"])
    assert result.exit_code == 0
    assert "not yet implemented" in result.output.lower()


def test_verbose_flag(runner, cli_env):
    """Test -v flag doesn't break anything."""
    temp_dir, config_path = cli_env
    result = runner.invoke(cli, ["--config", str(config_path), "-v", "status"])
    assert result.exit_code == 0


def test_list_with_skills(runner, cli_env):
    """Test list with skills in DB."""
    temp_dir, config_path = cli_env
    db_path = temp_dir / "mem2skills.db"

    conn = sqlite3.connect(db_path)
    conn.execute(
        """INSERT INTO skills (skill_id, skill_name, display_name, state, tier, score, pinned, description)
        VALUES ('s1', 'test-skill', 'Test Skill', 'active', 'fresh', 0.8, 0, 'A test')"""
    )
    conn.commit()
    conn.close()

    result = runner.invoke(cli, ["--config", str(config_path), "list"])
    assert result.exit_code == 0
    assert "test-skill" in result.output


def test_pin_and_unpin(runner, cli_env):
    """Test pin and unpin with existing skill."""
    temp_dir, config_path = cli_env
    db_path = temp_dir / "mem2skills.db"

    conn = sqlite3.connect(db_path)
    conn.execute(
        """INSERT INTO skills (skill_id, skill_name, display_name, state, tier, score, pinned, description)
        VALUES ('s2', 'pin-test', 'Pin Test', 'active', 'fresh', 0.7, 0, 'test')"""
    )
    conn.commit()
    conn.close()

    result = runner.invoke(cli, ["--config", str(config_path), "pin", "pin-test"])
    assert result.exit_code == 0
    assert "Pinned" in result.output

    result = runner.invoke(cli, ["--config", str(config_path), "unpin", "pin-test"])
    assert result.exit_code == 0
    assert "Unpinned" in result.output


def test_review_with_staged_skills(runner, cli_env):
    """Test review with staged skills in DB."""
    temp_dir, config_path = cli_env
    db_path = temp_dir / "mem2skills.db"

    conn = sqlite3.connect(db_path)
    conn.execute(
        """INSERT INTO skills (skill_id, skill_name, display_name, state, tier, score, pinned, description)
        VALUES ('s10', 'staged-skill', 'Staged Skill', 'staged', 'fresh', 0.72, 0, 'A staged skill')"""
    )
    conn.commit()
    conn.close()

    result = runner.invoke(cli, ["--config", str(config_path), "review"])
    assert result.exit_code == 0
    assert "Staged Skills:" in result.output
    assert "staged-skill" in result.output
    assert "0.72" in result.output
    assert "promote" in result.output.lower()


def test_review_with_merge_proposals(runner, cli_env):
    """Test review shows pending merge proposals."""
    temp_dir, config_path = cli_env
    db_path = temp_dir / "mem2skills.db"

    conn = sqlite3.connect(db_path)
    conn.execute(
        """INSERT INTO skills (skill_id, skill_name, display_name, state, tier, score, pinned, description)
        VALUES ('sa', 'skill-a', 'Skill A', 'active', 'fresh', 0.8, 0, 'A')"""
    )
    conn.execute(
        """INSERT INTO skills (skill_id, skill_name, display_name, state, tier, score, pinned, description)
        VALUES ('sb', 'skill-b', 'Skill B', 'active', 'fresh', 0.7, 0, 'B')"""
    )
    conn.execute(
        """INSERT INTO skill_merge_proposals (skill_a_id, skill_b_id, similarity, status)
        VALUES ('sa', 'sb', 0.91, 'pending')"""
    )
    conn.commit()
    conn.close()

    result = runner.invoke(cli, ["--config", str(config_path), "review"])
    assert result.exit_code == 0
    assert "Merge Proposals" in result.output
    assert "skill-a" in result.output
    assert "skill-b" in result.output
    assert "0.91" in result.output


def test_diff_with_staged_skill(runner, cli_env):
    """Test diff with a staged skill file."""
    temp_dir, config_path = cli_env
    staging_dir = temp_dir / "staging"
    skill_dir = staging_dir / "my-skill"
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text("# My Skill\n\nNew content\n")

    result = runner.invoke(cli, ["--config", str(config_path), "diff", "my-skill"])
    assert result.exit_code == 0
    # Should show diff (new file vs nothing)
    assert "My Skill" in result.output or "staged/my-skill" in result.output


def test_diff_staged_vs_installed(runner, cli_env):
    """Test diff between staged and installed versions."""
    temp_dir, config_path = cli_env

    # Create staged version
    staged = temp_dir / "staging" / "diff-skill"
    staged.mkdir(parents=True, exist_ok=True)
    (staged / "SKILL.md").write_text("# Diff Skill\n\nUpdated content\n")

    # Create installed version
    installed = temp_dir / "skills" / "diff-skill"
    installed.mkdir(parents=True, exist_ok=True)
    (installed / "SKILL.md").write_text("# Diff Skill\n\nOriginal content\n")

    result = runner.invoke(cli, ["--config", str(config_path), "diff", "diff-skill"])
    assert result.exit_code == 0
    assert "Updated content" in result.output or "Original content" in result.output


def test_diff_no_differences(runner, cli_env):
    """Test diff when staged and installed are identical."""
    temp_dir, config_path = cli_env

    content = "# Same Skill\n\nSame content\n"
    staged = temp_dir / "staging" / "same-skill"
    staged.mkdir(parents=True, exist_ok=True)
    (staged / "SKILL.md").write_text(content)

    installed = temp_dir / "skills" / "same-skill"
    installed.mkdir(parents=True, exist_ok=True)
    (installed / "SKILL.md").write_text(content)

    result = runner.invoke(cli, ["--config", str(config_path), "diff", "same-skill"])
    assert result.exit_code == 0
    assert "No differences" in result.output


def test_export_with_target(runner, cli_env):
    """Test export with specific target platform."""
    temp_dir, config_path = cli_env
    result = runner.invoke(cli, ["--config", str(config_path), "export", "--target", "claude-code"])
    assert result.exit_code == 0
    assert "claude-code" in result.output
    assert "not yet implemented" in result.output.lower()


def test_export_with_dry_run(runner, cli_env):
    """Test export with --dry-run flag."""
    temp_dir, config_path = cli_env
    result = runner.invoke(cli, ["--config", str(config_path), "export", "--dry-run"])
    assert result.exit_code == 0
    assert "not yet implemented" in result.output.lower()


def test_run_full_pipeline(runner, cli_env):
    """Test run command (full pipeline) with no data."""
    temp_dir, config_path = cli_env
    result = runner.invoke(cli, ["--config", str(config_path), "run"])
    assert result.exit_code == 0
    assert "Pipeline complete" in result.output


def test_analyze_with_min_score(runner, cli_env):
    """Test analyze with --min-score flag."""
    temp_dir, config_path = cli_env
    result = runner.invoke(cli, ["--config", str(config_path), "analyze", "--min-score", "0.9"])
    assert result.exit_code == 0


def test_analyze_with_pattern_type(runner, cli_env):
    """Test analyze with --pattern-type flag."""
    temp_dir, config_path = cli_env
    result = runner.invoke(cli, ["--config", str(config_path), "analyze", "--pattern-type", "tool_sequence"])
    assert result.exit_code == 0


def test_extract_no_database(runner, temp_dir):
    """Test extract fails when database doesn't exist."""
    config_data = {
        "paths": {
            "claude_projects": str(temp_dir / "projects"),
            "claude_skills": str(temp_dir / "skills"),
            "mem2skills_root": str(temp_dir),
            "database": str(temp_dir / "nonexistent.db"),
            "staging": str(temp_dir / "staging"),
            "archive": str(temp_dir / "archive"),
        },
    }
    config_path = temp_dir / "config.yaml"
    config_path.write_text(yaml.dump(config_data))

    result = runner.invoke(cli, ["--config", str(config_path), "extract"])
    assert result.exit_code != 0
    assert "not initialized" in result.output.lower() or "init" in result.output.lower()


def test_analyze_no_database(runner, temp_dir):
    """Test analyze fails when database doesn't exist."""
    config_data = {
        "paths": {
            "claude_projects": str(temp_dir / "projects"),
            "claude_skills": str(temp_dir / "skills"),
            "mem2skills_root": str(temp_dir),
            "database": str(temp_dir / "nonexistent.db"),
            "staging": str(temp_dir / "staging"),
            "archive": str(temp_dir / "archive"),
        },
    }
    config_path = temp_dir / "config.yaml"
    config_path.write_text(yaml.dump(config_data))

    result = runner.invoke(cli, ["--config", str(config_path), "analyze"])
    assert result.exit_code != 0
    assert "not initialized" in result.output.lower() or "init" in result.output.lower()


def test_config_show_displays_yaml(runner, cli_env):
    """Test config --show displays YAML configuration."""
    temp_dir, config_path = cli_env
    result = runner.invoke(cli, ["--config", str(config_path), "config", "--show"])
    assert result.exit_code == 0
    assert "paths" in result.output
    assert "extraction" in result.output or "database" in result.output


def test_config_set_string(runner, cli_env):
    """Test config --set with a string value."""
    temp_dir, config_path = cli_env
    result = runner.invoke(cli, ["--config", str(config_path), "config", "--set", "analysis.min_frequency", "5"])
    assert result.exit_code == 0
    assert "Set analysis.min_frequency" in result.output


def test_config_set_bool(runner, cli_env):
    """Test config --set with a boolean value."""
    temp_dir, config_path = cli_env
    result = runner.invoke(cli, ["--config", str(config_path), "config", "--set", "extraction.incremental", "true"])
    assert result.exit_code == 0
    assert "Set extraction.incremental" in result.output


def test_config_set_float(runner, cli_env):
    """Test config --set with a float value."""
    temp_dir, config_path = cli_env
    result = runner.invoke(cli, ["--config", str(config_path), "config", "--set", "analysis.min_score", "0.7"])
    assert result.exit_code == 0
    assert "Set analysis.min_score" in result.output


def test_config_no_flags(runner, cli_env):
    """Test config with no flags shows usage hint."""
    temp_dir, config_path = cli_env
    result = runner.invoke(cli, ["--config", str(config_path), "config"])
    assert result.exit_code == 0
    assert "--show" in result.output or "--set" in result.output


def test_retire_existing_skill(runner, cli_env):
    """Test retire with an existing active skill."""
    temp_dir, config_path = cli_env
    db_path = temp_dir / "mem2skills.db"

    conn = sqlite3.connect(db_path)
    conn.execute(
        """INSERT INTO skills (skill_id, skill_name, display_name, state, tier, score, pinned, description)
        VALUES ('s20', 'retire-me', 'Retire Me', 'active', 'fresh', 0.6, 0, 'To be retired')"""
    )
    conn.commit()
    conn.close()

    # Create the skill file in skills dir so retire can archive it
    skill_dir = temp_dir / "skills" / "retire-me"
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text("# Retire Me\n")

    result = runner.invoke(cli, ["--config", str(config_path), "retire", "retire-me"])
    assert result.exit_code == 0
    assert "Retired" in result.output or "retire-me" in result.output


def test_unpin_existing_skill(runner, cli_env):
    """Test unpin with existing pinned skill."""
    temp_dir, config_path = cli_env
    db_path = temp_dir / "mem2skills.db"

    conn = sqlite3.connect(db_path)
    conn.execute(
        """INSERT INTO skills (skill_id, skill_name, display_name, state, tier, score, pinned, description)
        VALUES ('s30', 'pinned-skill', 'Pinned', 'active', 'fresh', 0.9, 1, 'Pinned skill')"""
    )
    conn.commit()
    conn.close()

    result = runner.invoke(cli, ["--config", str(config_path), "unpin", "pinned-skill"])
    assert result.exit_code == 0
    assert "Unpinned" in result.output

    # Verify in DB
    conn = sqlite3.connect(db_path)
    row = conn.execute("SELECT pinned FROM skills WHERE skill_name = 'pinned-skill'").fetchone()
    conn.close()
    assert row[0] == 0


def test_extract_with_no_memory_flag(runner, cli_env):
    """Test extract with --no-memory flag."""
    temp_dir, config_path = cli_env
    result = runner.invoke(cli, ["--config", str(config_path), "extract", "--no-memory"])
    assert result.exit_code == 0
    assert "Processed 0 sessions" in result.output


def test_extract_with_include_memory_flag(runner, cli_env):
    """Test extract with --include-memory flag."""
    temp_dir, config_path = cli_env
    result = runner.invoke(cli, ["--config", str(config_path), "extract", "--include-memory"])
    assert result.exit_code == 0
    assert "Processed 0 sessions" in result.output


def test_list_all_includes_retired(runner, cli_env):
    """Test list --all includes retired skills."""
    temp_dir, config_path = cli_env
    db_path = temp_dir / "mem2skills.db"

    conn = sqlite3.connect(db_path)
    conn.execute(
        """INSERT INTO skills (skill_id, skill_name, display_name, state, tier, score, pinned, description)
        VALUES ('s40', 'active-skill', 'Active', 'active', 'fresh', 0.8, 0, 'Active')"""
    )
    conn.execute(
        """INSERT INTO skills (skill_id, skill_name, display_name, state, tier, score, pinned, description)
        VALUES ('s41', 'retired-skill', 'Retired', 'retired', 'stale', 0.2, 0, 'Retired')"""
    )
    conn.commit()
    conn.close()

    # Without --all, retired should be excluded
    result = runner.invoke(cli, ["--config", str(config_path), "list"])
    assert result.exit_code == 0
    assert "active-skill" in result.output
    assert "retired-skill" not in result.output

    # With --all, retired should be included
    result = runner.invoke(cli, ["--config", str(config_path), "list", "--all"])
    assert result.exit_code == 0
    assert "active-skill" in result.output
    assert "retired-skill" in result.output


def test_status_with_skills_by_tier(runner, cli_env):
    """Test status shows skill tier breakdown."""
    temp_dir, config_path = cli_env
    db_path = temp_dir / "mem2skills.db"

    conn = sqlite3.connect(db_path)
    conn.execute(
        """INSERT INTO skills (skill_id, skill_name, display_name, state, tier, score, pinned, description)
        VALUES ('st1', 'fresh-skill', 'Fresh', 'active', 'fresh', 0.9, 0, 'Fresh')"""
    )
    conn.execute(
        """INSERT INTO skills (skill_id, skill_name, display_name, state, tier, score, pinned, description)
        VALUES ('st2', 'aging-skill', 'Aging', 'active', 'aging', 0.5, 0, 'Aging')"""
    )
    conn.commit()
    conn.close()

    result = runner.invoke(cli, ["--config", str(config_path), "status"])
    assert result.exit_code == 0
    assert "Active skill tiers:" in result.output
    assert "fresh:" in result.output


def test_synthesize_no_database(runner, temp_dir):
    """Test synthesize fails when database doesn't exist."""
    config_data = {
        "paths": {
            "claude_projects": str(temp_dir / "projects"),
            "claude_skills": str(temp_dir / "skills"),
            "mem2skills_root": str(temp_dir),
            "database": str(temp_dir / "nonexistent.db"),
            "staging": str(temp_dir / "staging"),
            "archive": str(temp_dir / "archive"),
        },
    }
    config_path = temp_dir / "config.yaml"
    config_path.write_text(yaml.dump(config_data))

    result = runner.invoke(cli, ["--config", str(config_path), "synthesize"])
    assert result.exit_code != 0


def test_retire_no_database(runner, temp_dir):
    """Test retire fails when database doesn't exist."""
    config_data = {
        "paths": {
            "claude_projects": str(temp_dir / "projects"),
            "claude_skills": str(temp_dir / "skills"),
            "mem2skills_root": str(temp_dir),
            "database": str(temp_dir / "nonexistent.db"),
            "staging": str(temp_dir / "staging"),
            "archive": str(temp_dir / "archive"),
        },
    }
    config_path = temp_dir / "config.yaml"
    config_path.write_text(yaml.dump(config_data))

    result = runner.invoke(cli, ["--config", str(config_path), "retire", "some-skill"])
    assert result.exit_code != 0


def test_update_no_database(runner, temp_dir):
    """Test update fails when database doesn't exist."""
    config_data = {
        "paths": {
            "claude_projects": str(temp_dir / "projects"),
            "claude_skills": str(temp_dir / "skills"),
            "mem2skills_root": str(temp_dir),
            "database": str(temp_dir / "nonexistent.db"),
            "staging": str(temp_dir / "staging"),
            "archive": str(temp_dir / "archive"),
        },
    }
    config_path = temp_dir / "config.yaml"
    config_path.write_text(yaml.dump(config_data))

    result = runner.invoke(cli, ["--config", str(config_path), "update"])
    assert result.exit_code != 0


def test_promote_no_database(runner, temp_dir):
    """Test promote fails when database doesn't exist."""
    config_data = {
        "paths": {
            "claude_projects": str(temp_dir / "projects"),
            "claude_skills": str(temp_dir / "skills"),
            "mem2skills_root": str(temp_dir),
            "database": str(temp_dir / "nonexistent.db"),
            "staging": str(temp_dir / "staging"),
            "archive": str(temp_dir / "archive"),
        },
    }
    config_path = temp_dir / "config.yaml"
    config_path.write_text(yaml.dump(config_data))

    result = runner.invoke(cli, ["--config", str(config_path), "promote", "some-skill"])
    assert result.exit_code != 0


def test_status_no_database(runner, temp_dir):
    """Test status fails when database doesn't exist."""
    config_data = {
        "paths": {
            "claude_projects": str(temp_dir / "projects"),
            "claude_skills": str(temp_dir / "skills"),
            "mem2skills_root": str(temp_dir),
            "database": str(temp_dir / "nonexistent.db"),
            "staging": str(temp_dir / "staging"),
            "archive": str(temp_dir / "archive"),
        },
    }
    config_path = temp_dir / "config.yaml"
    config_path.write_text(yaml.dump(config_data))

    result = runner.invoke(cli, ["--config", str(config_path), "status"])
    assert result.exit_code != 0


def test_list_no_database(runner, temp_dir):
    """Test list fails when database doesn't exist."""
    config_data = {
        "paths": {
            "claude_projects": str(temp_dir / "projects"),
            "claude_skills": str(temp_dir / "skills"),
            "mem2skills_root": str(temp_dir),
            "database": str(temp_dir / "nonexistent.db"),
            "staging": str(temp_dir / "staging"),
            "archive": str(temp_dir / "archive"),
        },
    }
    config_path = temp_dir / "config.yaml"
    config_path.write_text(yaml.dump(config_data))

    result = runner.invoke(cli, ["--config", str(config_path), "list"])
    assert result.exit_code != 0


def test_review_no_database(runner, temp_dir):
    """Test review fails when database doesn't exist."""
    config_data = {
        "paths": {
            "claude_projects": str(temp_dir / "projects"),
            "claude_skills": str(temp_dir / "skills"),
            "mem2skills_root": str(temp_dir),
            "database": str(temp_dir / "nonexistent.db"),
            "staging": str(temp_dir / "staging"),
            "archive": str(temp_dir / "archive"),
        },
    }
    config_path = temp_dir / "config.yaml"
    config_path.write_text(yaml.dump(config_data))

    result = runner.invoke(cli, ["--config", str(config_path), "review"])
    assert result.exit_code != 0


def test_pin_no_database(runner, temp_dir):
    """Test pin fails when database doesn't exist."""
    config_data = {
        "paths": {
            "claude_projects": str(temp_dir / "projects"),
            "claude_skills": str(temp_dir / "skills"),
            "mem2skills_root": str(temp_dir),
            "database": str(temp_dir / "nonexistent.db"),
            "staging": str(temp_dir / "staging"),
            "archive": str(temp_dir / "archive"),
        },
    }
    config_path = temp_dir / "config.yaml"
    config_path.write_text(yaml.dump(config_data))

    result = runner.invoke(cli, ["--config", str(config_path), "pin", "some-skill"])
    assert result.exit_code != 0


def test_unpin_no_database(runner, temp_dir):
    """Test unpin fails when database doesn't exist."""
    config_data = {
        "paths": {
            "claude_projects": str(temp_dir / "projects"),
            "claude_skills": str(temp_dir / "skills"),
            "mem2skills_root": str(temp_dir),
            "database": str(temp_dir / "nonexistent.db"),
            "staging": str(temp_dir / "staging"),
            "archive": str(temp_dir / "archive"),
        },
    }
    config_path = temp_dir / "config.yaml"
    config_path.write_text(yaml.dump(config_data))

    result = runner.invoke(cli, ["--config", str(config_path), "unpin", "some-skill"])
    assert result.exit_code != 0


def _enable_recall(config_path):
    """Flip recall.enabled on in an existing test config file."""
    data = yaml.safe_load(config_path.read_text())
    data["recall"] = {"enabled": True, "k": 5, "max_tokens": 800}
    config_path.write_text(yaml.dump(data))


def _insert_recall_skill(db_path):
    conn = sqlite3.connect(db_path)
    conn.execute(
        """INSERT INTO skills (skill_id, skill_name, display_name, state, tier, score, pinned, description)
        VALUES ('r1', 'bisect-regression', 'Bisect Regression', 'active', 'fresh', 0.9, 0,
                'Bisect a failing pytest regression with git bisect')"""
    )
    conn.commit()
    conn.close()


def test_doctor(runner, cli_env):
    """Test doctor reports schema version, pipeline reach, and recall readiness."""
    temp_dir, config_path = cli_env
    _insert_recall_skill(temp_dir / "mem2skills.db")

    result = runner.invoke(cli, ["--config", str(config_path), "doctor"])
    assert result.exit_code == 0
    assert "Schema version: 7" in result.output
    assert "sessions" in result.output
    assert "skill_ir" in result.output
    assert "active" in result.output
    assert "skills_fts:      present, 1 indexed rows" in result.output
    assert "recall.enabled:  False" in result.output


def test_doctor_no_database(runner, temp_dir):
    """Test doctor fails when database doesn't exist."""
    config_data = {
        "paths": {
            "mem2skills_root": str(temp_dir),
            "database": str(temp_dir / "nonexistent.db"),
        },
    }
    config_path = temp_dir / "doctor_config.yaml"
    config_path.write_text(yaml.dump(config_data))

    result = runner.invoke(cli, ["--config", str(config_path), "doctor"])
    assert result.exit_code != 0


def test_recall_prints_hits(runner, cli_env):
    """Test recall renders matching skills when enabled."""
    temp_dir, config_path = cli_env
    _insert_recall_skill(temp_dir / "mem2skills.db")
    _enable_recall(config_path)

    result = runner.invoke(
        cli, ["--config", str(config_path), "recall", "help me bisect this regression"]
    )
    assert result.exit_code == 0
    assert "Bisect Regression" in result.output


def test_recall_json_format(runner, cli_env):
    """Test recall --format json emits the raw ranked rows."""
    temp_dir, config_path = cli_env
    _insert_recall_skill(temp_dir / "mem2skills.db")
    _enable_recall(config_path)

    result = runner.invoke(
        cli,
        ["--config", str(config_path), "recall", "bisect regression", "--k", "3", "--format", "json"],
    )
    assert result.exit_code == 0
    rows = json.loads(result.output)
    assert rows[0]["skill_name"] == "bisect-regression"


def test_recall_disabled_prints_nothing(runner, cli_env):
    """Test recall is silent and exits 0 when recall.enabled is false."""
    temp_dir, config_path = cli_env
    _insert_recall_skill(temp_dir / "mem2skills.db")

    result = runner.invoke(
        cli, ["--config", str(config_path), "recall", "help me bisect this regression"]
    )
    assert result.exit_code == 0
    assert result.output == ""


def test_recall_no_matches_prints_nothing(runner, cli_env):
    """Test recall exits 0 with empty stdout when nothing matches."""
    temp_dir, config_path = cli_env
    _insert_recall_skill(temp_dir / "mem2skills.db")
    _enable_recall(config_path)

    result = runner.invoke(
        cli, ["--config", str(config_path), "recall", "unrelated kubernetes helm chart"]
    )
    assert result.exit_code == 0
    assert result.output == ""


def _enable_learning(config_path, **overrides):
    """Flip learning.enabled on in an existing test config file."""
    data = yaml.safe_load(config_path.read_text())
    data["learning"] = {"enabled": True, "holdout_rate": 0.0, "trial_slots": 0, **overrides}
    config_path.write_text(yaml.dump(data))


def _insert_trial_skill(db_path):
    """A staged, non-trivial candidate: eligible for a recall trial slot."""
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO patterns (pattern_id, pattern_type, description, tool_sequence, "
        "frequency, score, first_seen, last_seen) VALUES "
        "('p-trial', 'tool_sequence', 'p', 'Bash|WebFetch|Edit', 3, 0.5, "
        "'2026-01-01T00:00:00', '2026-01-01T00:00:00')"
    )
    conn.execute(
        """INSERT INTO skills (skill_id, skill_name, display_name, state, tier, score,
                               pinned, description, pattern_id)
        VALUES ('t1', 'bisect-trial', 'Bisect Trial', 'staged', 'fresh', 0.4, 0,
                'Bisect a failing pytest regression by hand', 'p-trial')"""
    )
    conn.commit()
    conn.close()


def test_recall_trial_slot_only_when_learning_enabled(runner, cli_env):
    """Test staged candidates are explored only with the switch on."""
    temp_dir, config_path = cli_env
    _insert_recall_skill(temp_dir / "mem2skills.db")
    _insert_trial_skill(temp_dir / "mem2skills.db")
    _enable_recall(config_path)

    off = runner.invoke(
        cli, ["--config", str(config_path), "recall", "bisect regression",
              "--k", "2", "--format", "json"],
    )
    assert off.exit_code == 0
    assert [r["skill_id"] for r in json.loads(off.output)] == ["r1"]

    _enable_learning(config_path, trial_slots=1)
    on = runner.invoke(
        cli, ["--config", str(config_path), "recall", "bisect regression",
              "--k", "2", "--format", "json"],
    )
    assert on.exit_code == 0
    # The trial occupies the *last* slot, so it is never rendered ahead of — nor
    # able to displace — a skill that already earned its place.
    assert [r["skill_id"] for r in json.loads(on.output)] == ["r1", "t1"]


def test_recall_spools_one_impression_per_hit(runner, cli_env):
    """Test recall spools an impression per returned skill when learning is on."""
    temp_dir, config_path = cli_env
    _insert_recall_skill(temp_dir / "mem2skills.db")
    _enable_recall(config_path)
    _enable_learning(config_path)

    result = runner.invoke(
        cli,
        ["--config", str(config_path), "recall", "bisect regression",
         "--session-key", "sess-abc", "--project", "demo-proj"],
    )
    assert result.exit_code == 0

    spool = temp_dir / "impressions.jsonl"
    lines = [json.loads(ln) for ln in spool.read_text().splitlines() if ln.strip()]
    assert len(lines) == 1
    assert lines[0]["skill_id"] == "r1"
    assert lines[0]["session_key"] == "sess-abc"
    assert lines[0]["project_name"] == "demo-proj"
    assert lines[0]["rendered"] == 1
    assert lines[0]["rank"] == 1


def test_recall_spools_nothing_when_learning_disabled(runner, cli_env):
    """Test the spool is never created while learning.enabled is false."""
    temp_dir, config_path = cli_env
    _insert_recall_skill(temp_dir / "mem2skills.db")
    _enable_recall(config_path)

    result = runner.invoke(
        cli, ["--config", str(config_path), "recall", "bisect regression"]
    )
    assert result.exit_code == 0
    assert "Bisect Regression" in result.output
    assert not (temp_dir / "impressions.jsonl").exists()


def test_recall_spool_never_contains_the_raw_prompt(runner, cli_env):
    """Test only a term hash is spooled — prompts carry secrets and hostnames."""
    temp_dir, config_path = cli_env
    _insert_recall_skill(temp_dir / "mem2skills.db")
    _enable_recall(config_path)
    _enable_learning(config_path)

    prompt = "bisect regression on proddb7 internal for acmecorp"
    result = runner.invoke(cli, ["--config", str(config_path), "recall", prompt])
    assert result.exit_code == 0

    spooled = (temp_dir / "impressions.jsonl").read_text()
    assert prompt not in spooled
    for term in ("proddb7", "internal", "acmecorp", "bisect", "regression"):
        assert term not in spooled
    record = json.loads(spooled.splitlines()[0])
    assert len(record["query_hash"]) == 64
    assert record["term_count"] == 6  # 7 words; the 2-char "on" is below the term floor


def test_recall_holdout_logs_without_rendering(runner, cli_env):
    """Test the control arm records the impression but injects nothing."""
    temp_dir, config_path = cli_env
    _insert_recall_skill(temp_dir / "mem2skills.db")
    _enable_recall(config_path)
    _enable_learning(config_path, holdout_rate=1.0)

    result = runner.invoke(
        cli, ["--config", str(config_path), "recall", "bisect regression"]
    )
    assert result.exit_code == 0
    assert result.output == ""

    record = json.loads((temp_dir / "impressions.jsonl").read_text().splitlines()[0])
    assert record["rendered"] == 0


def test_learn_noop_when_disabled(runner, cli_env):
    """Test m2s learn exits 0 without touching anything while the switch is off."""
    temp_dir, config_path = cli_env

    result = runner.invoke(cli, ["--config", str(config_path), "learn"])
    assert result.exit_code == 0
    assert "disabled" in result.output.lower()

    conn = sqlite3.connect(temp_dir / "mem2skills.db")
    assert conn.execute("SELECT COUNT(*) FROM recall_impressions").fetchone()[0] == 0
    conn.close()


def test_learn_ingests_the_spool(runner, cli_env):
    """Test m2s learn drains the spool into recall_impressions when enabled."""
    temp_dir, config_path = cli_env
    _insert_recall_skill(temp_dir / "mem2skills.db")
    _enable_learning(config_path)

    (temp_dir / "impressions.jsonl").write_text(json.dumps({
        "skill_id": "r1",
        "session_key": "sess-1",
        "project_name": "p",
        "query_hash": "0" * 64,
        "term_count": 2,
        "rank": 1,
        "state_at_recall": "active",
        "rendered": 1,
        "recalled_at": "2026-01-01T00:00:00+00:00",
    }) + "\n")

    result = runner.invoke(cli, ["--config", str(config_path), "learn"])
    assert result.exit_code == 0
    assert "Impressions ingested: 1" in result.output

    conn = sqlite3.connect(temp_dir / "mem2skills.db")
    assert conn.execute("SELECT COUNT(*) FROM recall_impressions").fetchone()[0] == 1
    conn.close()
    assert not (temp_dir / "impressions.jsonl").exists()


def test_learn_dry_run_writes_nothing(runner, cli_env):
    """Test --dry-run reports but leaves the spool and database alone."""
    temp_dir, config_path = cli_env
    _insert_recall_skill(temp_dir / "mem2skills.db")
    _enable_learning(config_path)
    spool = temp_dir / "impressions.jsonl"
    spool.write_text(json.dumps({
        "skill_id": "r1", "session_key": "s", "query_hash": "0" * 64,
        "term_count": 1, "rank": 1, "state_at_recall": "active",
        "rendered": 1, "recalled_at": "2026-01-01T00:00:00+00:00",
    }) + "\n")

    result = runner.invoke(cli, ["--config", str(config_path), "learn", "--dry-run"])
    assert result.exit_code == 0

    conn = sqlite3.connect(temp_dir / "mem2skills.db")
    assert conn.execute("SELECT COUNT(*) FROM recall_impressions").fetchone()[0] == 0
    conn.close()
    assert spool.exists()


def test_doctor_reports_learning_readiness(runner, cli_env):
    """Test doctor surfaces the learning switch, spool size and impression tallies."""
    temp_dir, config_path = cli_env
    _insert_recall_skill(temp_dir / "mem2skills.db")

    result = runner.invoke(cli, ["--config", str(config_path), "doctor"])
    assert result.exit_code == 0
    assert "Learning readiness:" in result.output
    assert "learning.enabled: False" in result.output
    assert "evidence columns: present" in result.output
    assert "impression spool: 0 bytes" in result.output
    assert "impressions:      0" in result.output


def test_recall_no_database(runner, temp_dir):
    """Test recall exits 0 silently when the database is missing."""
    config_data = {
        "paths": {
            "mem2skills_root": str(temp_dir),
            "database": str(temp_dir / "nonexistent.db"),
        },
        "recall": {"enabled": True},
    }
    config_path = temp_dir / "recall_config.yaml"
    config_path.write_text(yaml.dump(config_data))

    result = runner.invoke(cli, ["--config", str(config_path), "recall", "anything at all"])
    assert result.exit_code == 0
    assert result.output == ""


def test_graph_audit_reports_and_records(runner, cli_env):
    """Test graph audit prints per-check counts and only writes with --record."""
    temp_dir, config_path = cli_env
    db_path = temp_dir / "mem2skills.db"
    _insert_recall_skill(db_path)  # active skill with no pattern edge: KG1 fails

    result = runner.invoke(cli, ["--config", str(config_path), "graph", "audit"])
    assert result.exit_code == 0
    assert "provenance connectivity" in result.output
    assert "would be refused promotion" in result.output
    conn = sqlite3.connect(db_path)
    assert conn.execute("SELECT COUNT(*) FROM graph_audits").fetchone()[0] == 0

    recorded = runner.invoke(cli, ["--config", str(config_path), "graph", "audit", "--record"])
    assert recorded.exit_code == 0
    assert conn.execute(
        "SELECT verdict FROM graph_audits WHERE skill_id='r1' AND check_id='KG1'"
    ).fetchone()[0] == "fail"
    conn.close()


def test_graph_audit_json(runner, cli_env):
    """Test graph audit --json emits the summary and the blocked map."""
    temp_dir, config_path = cli_env
    _insert_recall_skill(temp_dir / "mem2skills.db")

    result = runner.invoke(cli, ["--config", str(config_path), "graph", "audit", "--json"])
    assert result.exit_code == 0
    report = json.loads(result.output)
    assert report["summary"]["skills_audited"] == 1
    assert "r1" in report["blocked"]
