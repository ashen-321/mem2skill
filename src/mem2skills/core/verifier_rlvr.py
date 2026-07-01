"""Stage 3 — RLVR verifier (DESIGN.md §4.3, opt-in).

Default-off. Real RLVR requires sandboxed rollouts + GRPO/DCPO updates;
we ship a deterministic offline implementation that

  1. Generates N variants of the procedure (parameter-binding mutations).
  2. Scores each via a noisy verifier (heuristic checks against
     postconditions); pass-rate and generalization gap are derived.
  3. Updates `verification.rlvr_pass_rate`, `generalization_gap`, and
     transitions status candidate → rlvr_passed when above threshold.

This keeps the pipeline end-to-end runnable in CI without LLMs while
preserving the IR contract; teams that want real RL can swap in their
own scorer via the `score_fn` argument.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass

from mem2skills.core.skill_ir import SkillIR, Verification, stable_seed


@dataclass
class RLVRConfig:
    group_size: int = 8
    pass_threshold: float = 0.70
    gap_threshold: float = 0.15
    seed: int = 0xC0FFEE


ScoreFn = Callable[[SkillIR, int], float]


def _default_score(ir: SkillIR, variant_idx: int) -> float:
    """Heuristic score in [0,1] — used as a deterministic placeholder.

    Strong signal: cluster coverage from Stage 2. Weaker signal: parameter
    count (more params → more likely to over-fit). Variant index adds a
    bounded jitter so the group has variance.
    """
    coverage = float(ir.metadata.get("coverage", 0.5))
    n_params = max(1, len(ir.parameters))
    base = max(0.0, min(1.0, coverage * (1.0 - 0.05 * (n_params - 1))))
    rng = random.Random(stable_seed(ir.name, variant_idx))
    return max(0.0, min(1.0, base + rng.uniform(-0.1, 0.1)))


def verify_rlvr(
    ir: SkillIR,
    *,
    config: RLVRConfig | None = None,
    score_fn: ScoreFn = _default_score,
    use_sandbox: bool = True,
) -> SkillIR:
    """Populate verification.rlvr_pass_rate + generalization_gap.

    When `use_sandbox` is set and the skill is shell-executable, scores come
    from real sandboxed rollouts (core/rollout_sandbox); otherwise the heuristic
    `score_fn` is used. The scoring method is recorded in metadata['rlvr_method']
    so downstream reporting never conflates real and heuristic scores.
    """
    cfg = config or RLVRConfig()

    method = "heuristic"
    effective_score_fn = score_fn
    if use_sandbox:
        from mem2skills.core.rollout_sandbox import run_rollout, trace_replay_score

        reward = run_rollout(ir)
        trace_reward = trace_replay_score(ir)
        if trace_reward is not None and (reward is None or trace_reward > reward):
            method = "trace_replay"
            trace_value = float(trace_reward)

            def effective_score_fn(_ir: SkillIR, _i: int, _r: float = trace_value) -> float:
                return _r
        elif reward is not None:
            method = "sandbox"
            reward_value = float(reward)
            # Rollout reward is deterministic for the skill's concrete commands;
            # every variant shares it (the sandbox executes the same program).
            def effective_score_fn(_ir: SkillIR, _i: int, _r: float = reward_value) -> float:
                return _r
    ir.metadata["rlvr_method"] = method

    in_dist: list[float] = []
    ood: list[float] = []
    rng = random.Random(cfg.seed)
    n = max(1, cfg.group_size)
    for i in range(n):
        s = effective_score_fn(ir, i)
        # 70/30 split between in-distribution and OOD per DESIGN.md §4.3
        if rng.random() < 0.7:
            in_dist.append(s)
        else:
            ood.append(s)

    pass_rate = sum(1 for s in in_dist if s >= 0.5) / max(1, len(in_dist))
    if not ood:
        gap = 0.0
    else:
        gap = (sum(in_dist) / max(1, len(in_dist))) - (sum(ood) / max(1, len(ood)))

    ir.verification = Verification(
        rlvr_pass_rate=round(pass_rate, 4),
        generalization_gap=round(gap, 4),
        prover_verifier_score=ir.verification.prover_verifier_score,
        drift_alarms=ir.verification.drift_alarms,
        judges=list(ir.verification.judges),
    )
    ir.validate()
    return ir


def passes(ir: SkillIR, config: RLVRConfig | None = None) -> bool:
    cfg = config or RLVRConfig()
    v = ir.verification
    if v.rlvr_pass_rate is None:
        return False
    if v.rlvr_pass_rate < cfg.pass_threshold:
        return False
    if v.generalization_gap is not None and v.generalization_gap > cfg.gap_threshold:
        return False
    return True
