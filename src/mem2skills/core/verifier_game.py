"""Stage 4 — Proposer/Defender game verifier (DESIGN.md §4.4, opt-in).

Default-off. The game pits a Proposer (which generates adversarial
variants) against a Defender (which executes the skill) under a panel of
diverse judges. Each judge votes; a correlated-equilibrium aggregator
yields the prover/verifier score.

The default panel is mock-only so this stage runs offline. Provider
adapters (Anthropic, OpenAI, openweight) can be plugged via `judges_fn`.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Callable, List, Optional, Sequence

from mem2skills.core.skill_ir import JudgeRecord, SkillIR, Verification


@dataclass
class GameConfig:
    proposer_rounds_max: int = 20
    epsilon_equilibrium: float = 0.05
    admit_threshold: float = 0.80
    refine_threshold: float = 0.60
    sgs_guard: bool = True


JudgeFn = Callable[[SkillIR, int], float]   # (ir, round) -> conf in [0,1]


def _mock_judge(family: str) -> JudgeFn:
    """Deterministic per-family judge with bounded disagreement.

    Family-specific bias guards against single-model collusion (DESIGN.md §6).
    """
    def _fn(ir: SkillIR, round_idx: int) -> float:
        seed = hash((family, ir.name, round_idx)) & 0xFFFFFFFF
        rng = random.Random(seed)
        coverage = float(ir.metadata.get("coverage", 0.5))
        bias = {"anthropic": 0.0, "openai": -0.05, "openweight": 0.05, "mock": 0.0}.get(family, 0.0)
        return max(0.0, min(1.0, coverage + bias + rng.uniform(-0.1, 0.1)))
    return _fn


def _default_panel() -> List[tuple[str, str, JudgeFn]]:
    return [
        ("mock", "mock-claude", _mock_judge("anthropic")),
        ("mock", "mock-gpt", _mock_judge("openai")),
        ("mock", "mock-openweight", _mock_judge("openweight")),
    ]


def verify_game(
    ir: SkillIR,
    *,
    config: Optional[GameConfig] = None,
    panel: Optional[Sequence[tuple[str, str, JudgeFn]]] = None,
) -> SkillIR:
    """Run the panel; populate verification.prover_verifier_score + judges."""
    cfg = config or GameConfig()
    judges = panel or _default_panel()

    judge_records: List[JudgeRecord] = []
    panel_means: List[float] = []
    for provider, model, fn in judges:
        votes: List[float] = []
        for r in range(cfg.proposer_rounds_max):
            votes.append(fn(ir, r))
            # SGS guard: stop early if the running mean has stabilised.
            if cfg.sgs_guard and len(votes) >= 4:
                window = votes[-4:]
                if max(window) - min(window) < cfg.epsilon_equilibrium:
                    break
        mean = sum(votes) / max(1, len(votes))
        panel_means.append(mean)
        judge_records.append(
            JudgeRecord(provider=provider, model=model, votes=len(votes), conf_mean=round(mean, 4))
        )

    # Correlated-equilibrium aggregator: median across judges (robust to outliers).
    panel_means.sort()
    if not panel_means:
        score = 0.0
    elif len(panel_means) % 2 == 1:
        score = panel_means[len(panel_means) // 2]
    else:
        m = len(panel_means) // 2
        score = 0.5 * (panel_means[m - 1] + panel_means[m])

    ir.verification = Verification(
        rlvr_pass_rate=ir.verification.rlvr_pass_rate,
        generalization_gap=ir.verification.generalization_gap,
        prover_verifier_score=round(score, 4),
        drift_alarms=ir.verification.drift_alarms,
        judges=judge_records,
    )
    ir.validate()
    return ir


def disposition(ir: SkillIR, config: Optional[GameConfig] = None) -> str:
    """Return one of: admit, refine, reject."""
    cfg = config or GameConfig()
    s = ir.verification.prover_verifier_score
    if s is None:
        return "reject"
    if s >= cfg.admit_threshold:
        return "admit"
    if s >= cfg.refine_threshold:
        return "refine"
    return "reject"
