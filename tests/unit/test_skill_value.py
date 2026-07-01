"""Tests for the shared skill-value gates (skill_value.py)."""

from mem2skills.core.episode import EpisodeBundle, ToolCallRecord
from mem2skills.core.skill_value import (
    MIN_COMMAND_SIGNAL,
    bundle_skill_value,
    command_signal,
    normalize_command,
    pattern_is_low_value,
)


def _bundle(episode_id, calls, signal="unknown"):
    return EpisodeBundle(
        episode_id=episode_id,
        session_id="sess-1",
        project_name="proj-a",
        task_intent="do the thing",
        observable_outcome="done",
        success_signal=signal,
        tool_calls=calls,
    )


class TestNormalizeCommand:
    def test_trivial_head_only(self):
        assert normalize_command("ls -la /tmp") == "ls"

    def test_subcommand_cli_keeps_sub(self):
        assert normalize_command("git rebase -i main") == "git rebase"
        assert normalize_command("pip install pytest") == "pip install"
        assert normalize_command("uv run pytest tests/") == "uv run"

    def test_unknown_tool_head_only(self):
        assert normalize_command("tectonic paper.tex") == "tectonic"

    def test_python_module_form(self):
        assert normalize_command("python -m pytest tests/") == "python -m pytest"

    def test_empty(self):
        assert normalize_command("") == ""


class TestCommandSignal:
    def test_low_value_subcommand_is_zero(self):
        assert command_signal("git status") == 0.0
        assert command_signal("git log --oneline") == 0.0

    def test_high_value_single_token(self):
        assert command_signal("pytest tests/ -x") == 1.0
        assert command_signal("make build") == 1.0

    def test_high_value_subcommand(self):
        assert command_signal("uv run pytest") == 1.0
        assert command_signal("git rebase -i main") == 1.0

    def test_python_dash_m_judged_by_module(self):
        assert command_signal("python -m pytest tests/") == 1.0
        assert command_signal("python3 -m pytest") == 1.0

    def test_unknown_single_token_below_gate(self):
        assert command_signal("tectonic") < MIN_COMMAND_SIGNAL
        assert command_signal("curl") < MIN_COMMAND_SIGNAL

    def test_unknown_multi_token_above_gate(self):
        assert command_signal("terraform apply -auto-approve") >= MIN_COMMAND_SIGNAL


class TestRecoveryLoophole:
    def test_failed_trivial_command_does_not_inflate(self):
        """A failed `ls` must not promote a navigation cluster past the gate."""
        b = _bundle("e1", [
            ToolCallRecord(tool="Bash", args={"command": "ls /nodir"}, seq=0, exit_code=2),
            ToolCallRecord(tool="Bash", args={"command": "pwd"}, seq=1, exit_code=0),
            ToolCallRecord(tool="Read", args={"file_path": "/repo/README.md"}, seq=2),
        ])
        assert bundle_skill_value(b) < 0.55

    def test_failed_high_value_command_still_counts(self):
        b = _bundle("e2", [
            ToolCallRecord(tool="Bash", args={"command": "pytest tests/"}, seq=0, exit_code=1),
            ToolCallRecord(tool="Edit", args={"file_path": "/repo/src/x.py"}, seq=1),
        ])
        assert bundle_skill_value(b) >= 0.55

    def test_failed_non_bash_tool_still_counts(self):
        b = _bundle("e3", [
            ToolCallRecord(tool="Read", args={"file_path": "/gone.py"}, seq=0, error="not found"),
            ToolCallRecord(tool="Edit", args={"file_path": "/repo/src/x.py"}, seq=1),
        ])
        assert bundle_skill_value(b) >= 0.55


class TestPatternIsLowValue:
    def test_trivial_command_pattern(self):
        assert pattern_is_low_value("command_pattern", "ls", {"command": "ls"})
        assert pattern_is_low_value("command_pattern", "git status", {})
        assert pattern_is_low_value("command_pattern", "tectonic", {})

    def test_high_value_command_pattern(self):
        assert not pattern_is_low_value("command_pattern", "pytest", {})
        assert not pattern_is_low_value("command_pattern", "pip install", {})

    def test_all_basic_tool_sequence(self):
        assert pattern_is_low_value("tool_sequence", "Read|Grep|Edit", {})

    def test_distinctive_tool_sequence(self):
        assert not pattern_is_low_value("tool_sequence", "Read|Agent|Edit", {})

    def test_unclassified_basic_error_recovery(self):
        assert pattern_is_low_value(
            "error_recovery", "Bash|Read|Edit", {"error_type": "unknown"}
        )

    def test_classified_error_recovery_kept(self):
        assert not pattern_is_low_value(
            "error_recovery", "Bash|Read|Edit", {"error_type": "test-failure"}
        )

    def test_same_project_file_association(self):
        assert pattern_is_low_value(
            "file_association", "/a/x.py|/a/y.py", {"projects": ["proj-a"]}
        )

    def test_cross_project_file_association_kept(self):
        assert not pattern_is_low_value(
            "file_association",
            "/a/pyproject.toml|/a/setup.cfg",
            {"projects": ["proj-a", "proj-b"]},
        )

    def test_scratch_file_association(self):
        assert pattern_is_low_value(
            "file_association",
            "/a/test_x.py|/a/y.py",
            {"projects": ["proj-a", "proj-b"]},
        )

    def test_preference_signal_never_low_value(self):
        assert not pattern_is_low_value("preference_signal", "always use uv", {})
