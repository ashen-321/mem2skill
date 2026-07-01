"""Unit tests for Stage 3 (RLVR) and Stage 4 (Game) verifiers."""

from mem2skills.core.skill_ir import (
    Procedure,
    Provenance,
    SkillIR,
)
from mem2skills.core.verifier_game import (
    GameConfig,
    build_panel_from_config,
    disposition,
    verify_game,
)
from mem2skills.core.verifier_rlvr import RLVRConfig, passes, verify_rlvr


def _ir(coverage: float = 0.9) -> SkillIR:
    return SkillIR(
        name="demo-skill",
        description="Demo skill for verifier tests.",
        procedure=Procedure(steps=[{"tool": "Bash", "args": {"command": "ls"}}]),
        provenance=Provenance(
            source_episodes=["ep-1", "ep-2"],
            induction_method="anti-unification",
            confidence=0.0,
        ),
        metadata={"intent_cluster": "demo", "coverage": coverage, "cluster_size": 5},
    )


class TestRLVR:
    def test_populates_fields(self):
        ir = verify_rlvr(_ir(coverage=0.95))
        assert ir.verification.rlvr_pass_rate is not None
        assert ir.verification.generalization_gap is not None
        ir.validate()

    def test_high_coverage_passes(self):
        # Heuristic path: coverage drives the score (sandbox would just run `ls`).
        ir = verify_rlvr(_ir(coverage=0.95), use_sandbox=False)
        assert passes(ir, RLVRConfig(pass_threshold=0.5))

    def test_low_coverage_fails(self):
        ir = verify_rlvr(_ir(coverage=0.05), use_sandbox=False)
        assert ir.verification.rlvr_pass_rate < 0.5

    def test_sandbox_overrides_coverage(self):
        """With the sandbox on, a runnable skill passes regardless of coverage —
        the score reflects real execution, not the heuristic."""
        ir = verify_rlvr(_ir(coverage=0.05))  # low coverage, but `ls` exits 0
        assert ir.metadata["rlvr_method"] == "sandbox"
        assert ir.verification.rlvr_pass_rate == 1.0

    def test_deterministic(self):
        ir1 = verify_rlvr(_ir())
        ir2 = verify_rlvr(_ir())
        assert ir1.verification.rlvr_pass_rate == ir2.verification.rlvr_pass_rate

    def test_deterministic_across_processes(self):
        """The real bug: builtin hash() is salted per-process (PYTHONHASHSEED),
        so reruns in fresh interpreters diverged. stable_seed() must fix it."""
        import os
        import subprocess
        import sys

        snippet = (
            "from mem2skills.core.verifier_rlvr import verify_rlvr;"
            "from mem2skills.core.verifier_game import verify_game;"
            "from mem2skills.core.skill_ir import SkillIR, Procedure, Provenance;"
            "ir=SkillIR(name='x',description='d',"
            "procedure=Procedure(steps=[{'tool':'Bash','args':{'command':'ls'}}]),"
            "provenance=Provenance(source_episodes=['e'],induction_method='anti-unification'),"
            "metadata={'coverage':0.8});"
            "ir=verify_game(verify_rlvr(ir));"
            "print(ir.verification.rlvr_pass_rate, ir.verification.prover_verifier_score)"
        )

        def _run():
            env = dict(os.environ, PYTHONHASHSEED="random")
            return subprocess.run(
                [sys.executable, "-c", snippet], capture_output=True, text=True, env=env
            ).stdout.strip()

        assert _run() == _run()


class TestGame:
    def test_panel_records_three_judges(self):
        ir = verify_game(_ir())
        assert len(ir.verification.judges) == 3
        models = {j.model for j in ir.verification.judges}
        assert "mock-claude" in models
        assert "mock-gpt" in models
        assert "mock-openweight" in models

    def test_score_in_range(self):
        ir = verify_game(_ir())
        s = ir.verification.prover_verifier_score
        assert 0.0 <= s <= 1.0

    def test_disposition_admits_high(self):
        ir = verify_game(_ir(coverage=0.95))
        assert disposition(ir, GameConfig(admit_threshold=0.5)) == "admit"

    def test_disposition_rejects_low(self):
        ir = verify_game(_ir(coverage=0.0))
        assert disposition(ir, GameConfig(refine_threshold=0.5)) == "reject"

    def test_sgs_early_stop(self):
        ir = verify_game(_ir(), config=GameConfig(proposer_rounds_max=20, sgs_guard=True))
        # With sgs_guard the per-judge vote count should be < proposer_rounds_max
        assert any(j.votes < 20 for j in ir.verification.judges)

    def test_build_panel_from_config_uses_mantle_tiers(self):
        class FakeMantleClient:
            def __init__(self):
                self.calls = []

            def judge(self, *, model: str, prompt: str, max_tokens: int) -> float:
                self.calls.append((model, prompt, max_tokens))
                return 0.78 if model == "cheap-model" else 0.91

        client = FakeMantleClient()
        cfg = GameConfig(
            proposer_rounds_max=1,
            admit_threshold=0.80,
            refine_threshold=0.60,
            escalation_margin=0.03,
        )
        panel = build_panel_from_config(
            [
                {
                    "provider": "bedrock-mantle",
                    "model": "cheap-model",
                    "fallback_model": "strong-model",
                    "endpoint": "https://mantle.example",
                }
            ],
            config=cfg,
            mantle_client=client,
        )
        ir = verify_game(_ir(), config=cfg, panel=panel)
        assert [call[0] for call in client.calls] == ["cheap-model", "strong-model"]
        assert ir.verification.judges[0].model == "strong-model"

    def test_build_panel_from_config_falls_back_when_mantle_fails(self):
        class FailingMantleClient:
            def judge(self, *, model: str, prompt: str, max_tokens: int) -> float:
                raise RuntimeError("boom")

        panel = build_panel_from_config(
            [
                {
                    "provider": "mantle",
                    "model": "cheap-model",
                    "endpoint": "https://mantle.example",
                }
            ],
            config=GameConfig(),
            mantle_client=FailingMantleClient(),
        )
        ir = verify_game(_ir(), panel=panel)
        assert ir.verification.judges[0].model == "fallback:cheap-model"
        assert 0.0 <= ir.verification.prover_verifier_score <= 1.0
