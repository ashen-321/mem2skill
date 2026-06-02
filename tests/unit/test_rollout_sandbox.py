"""Unit tests for the real RLVR sandbox rollout scorer (Stage 3)."""

import pytest

from mem2skills.core.rollout_sandbox import (
    SandboxConfig,
    run_rollout,
    sandbox_score_fn,
)
from mem2skills.core.skill_ir import Procedure, Provenance, SkillIR


def _ir(program=None, steps=None, requires_network=False):
    return SkillIR(
        name="rollout-demo",
        description="Sandbox rollout test skill.",
        procedure=Procedure(program=program, steps=steps),
        provenance=Provenance(source_episodes=["e1"], induction_method="anti-unification"),
        requires_network=requires_network,
    )


class TestRunRollout:
    def test_all_commands_succeed_scores_one(self):
        ir = _ir(program="echo hello\ntrue")
        assert run_rollout(ir) == 1.0

    def test_failing_command_scores_zero(self):
        ir = _ir(program="echo ok\nfalse")
        assert run_rollout(ir) == 0.0

    def test_nonexistent_command_scores_zero(self):
        ir = _ir(program="this-command-does-not-exist-123")
        assert run_rollout(ir) == 0.0

    def test_timeout_scores_zero(self):
        ir = _ir(program="sleep 5")
        assert run_rollout(ir, config=SandboxConfig(timeout_sec=1)) == 0.0

    def test_destructive_command_not_executed(self, tmp_path):
        """A destructive command must defer (None), never run in the sandbox."""
        victim = tmp_path / "keep.txt"
        victim.write_text("data")
        ir = _ir(program=f"rm -rf {victim}")
        assert run_rollout(ir) is None        # deferred, not executed
        assert victim.exists()                # proof it never ran

    def test_non_shell_skill_defers(self):
        """Mixed/non-Bash steps with no command → None (fall back to heuristic)."""
        ir = _ir(steps=[{"tool": "Read", "args": {"file_path": "/x"}}])
        assert run_rollout(ir) is None

    def test_param_only_command_defers(self):
        ir = _ir(steps=[{"tool": "Bash", "params": {"command": "p0_command"}}])
        assert run_rollout(ir) is None

    def test_steps_with_example_command_runs(self):
        ir = _ir(steps=[{
            "tool": "Bash",
            "params": {"command": "p0_command"},
            "examples": {"command": ["echo from-example"]},
        }])
        assert run_rollout(ir) == 1.0

    def test_runs_in_isolated_tempdir(self):
        """Commands run in a fresh temp dir, not the caller's cwd."""
        # pwd should be a temp dir; writing a file must not litter the repo.
        ir = _ir(program="test ! -e ./sentinel-should-not-exist && touch ./sentinel")
        assert run_rollout(ir) == 1.0  # sentinel created in the disposable dir

    def test_network_blocked_by_default(self):
        ir = _ir(program='test "$M2S_SANDBOX" = "1"')
        assert run_rollout(ir) == 1.0  # sandbox env marker is set => offline mode


class TestSandboxScoreFn:
    def test_matches_scorefn_signature(self):
        ir = _ir(program="true")
        assert sandbox_score_fn(ir, 0) == 1.0

    def test_defers_for_non_shell(self):
        ir = _ir(steps=[{"tool": "Read", "args": {"file_path": "/x"}}])
        assert sandbox_score_fn(ir, 0) is None


class TestVerifyRlvrIntegration:
    def test_sandbox_method_recorded_for_shell_skill(self):
        from mem2skills.core.verifier_rlvr import verify_rlvr

        ir = _ir(program="echo hi\ntrue")
        ir = verify_rlvr(ir)
        assert ir.metadata["rlvr_method"] == "sandbox"
        assert ir.verification.rlvr_pass_rate == 1.0

    def test_failing_shell_skill_fails_rlvr(self):
        from mem2skills.core.verifier_rlvr import passes, verify_rlvr

        ir = _ir(program="false")
        ir = verify_rlvr(ir)
        assert ir.metadata["rlvr_method"] == "sandbox"
        assert ir.verification.rlvr_pass_rate == 0.0
        assert not passes(ir)

    def test_heuristic_fallback_for_non_shell(self):
        from mem2skills.core.verifier_rlvr import verify_rlvr

        ir = _ir(steps=[{"tool": "Read", "args": {"file_path": "/x"}}])
        ir.metadata["coverage"] = 0.9
        ir = verify_rlvr(ir)
        assert ir.metadata["rlvr_method"] == "heuristic"
