"""Stage 5 — Curate (DESIGN.md §4.5).

Given a pool of admitted Skill IRs, select the active set with maximal
relevance and minimal redundancy via Maximal Marginal Relevance, capped
to one skill per intent cluster (correlated-equilibrium constraint).

The drift monitor watches per-skill invocation success and raises
quarantine when the rolling pass-rate falls below a threshold.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field

from mem2skills.core.skill_ir import SkillIR, signature
from mem2skills.privacy.redactor import Redactor, create_redactor

# ---- MMR ------------------------------------------------------------------

def _jaccard(a: SkillIR, b: SkillIR) -> float:
    """Cheap, deterministic similarity between two skills."""
    sa = set(_tokens(a))
    sb = set(_tokens(b))
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def _tokens(ir: SkillIR) -> list[str]:
    out = list(ir.parameters.keys())
    out.extend(p for p in ir.preconditions)
    out.extend(p for p in ir.postconditions)
    if ir.procedure.steps:
        out.extend(s.get("tool", "") for s in ir.procedure.steps if isinstance(s, dict))
    out.append(ir.metadata.get("intent_cluster", ""))
    return [t for t in out if t]


def _relevance(ir: SkillIR) -> float:
    """Skill-level relevance score: blends RLVR, game, and coverage."""
    v = ir.verification
    rlvr = v.rlvr_pass_rate or 0.0
    game = v.prover_verifier_score or 0.0
    cov = float(ir.metadata.get("coverage", 0.5))
    return 0.4 * rlvr + 0.4 * game + 0.2 * cov


def mmr_select(
    pool: Sequence[SkillIR],
    *,
    k: int = 20,
    lam: float = 0.65,
    min_diversity_tau: float = 0.30,
) -> list[SkillIR]:
    """Maximal Marginal Relevance selection."""
    selected: list[SkillIR] = []
    remaining: list[SkillIR] = list(pool)

    while remaining and len(selected) < k:
        best = None
        best_score = float("-inf")
        for cand in remaining:
            rel = _relevance(cand)
            if not selected:
                score = rel
            else:
                max_sim = max(_jaccard(cand, s) for s in selected)
                if max_sim > (1.0 - min_diversity_tau):
                    continue  # too redundant
                score = lam * rel - (1.0 - lam) * max_sim
            if score > best_score:
                best_score = score
                best = cand
        if best is None:
            break
        selected.append(best)
        remaining.remove(best)

    return selected


def _estimate_tokens(text: str) -> int:
    """Conservative token estimate: ~4 characters per token, rounded up."""
    return (len(text) + 3) // 4


def _render_skill(row: dict) -> str:
    """Render one recalled skill: header + description, no body.

    A skill still in `staged` reached the context through a learning trial slot
    rather than by earning its place, and says so: an unverified candidate must
    not be presented with the same authority as a promoted skill.
    """
    name = row.get("display_name") or row.get("skill_name") or row.get("skill_id") or ""
    description = (row.get("description") or "").strip()
    text = f"## {name}\n"
    if row.get("state") == "staged":
        text += "_(unverified trial candidate)_\n"
    if description:
        text += f"{description}\n"
    return text + "\n"


def render_context(
    ranked: Sequence[dict],
    *,
    max_tokens: int = 800,
    redactor: Redactor | None = None,
) -> str:
    """Render ranked skills (from `recall_skills`) into a budgeted context block.

    Greedy over the ranked order, stopping at the *first* item that overflows
    the remaining budget so that the output for a smaller budget is always a
    prefix of the output for a larger one.

    Args:
        ranked: Skill dicts in rank order (best first)
        max_tokens: Token budget for the whole rendered block
        redactor: Redactor to route rendered text through; a default one is
            created when omitted, since descriptions are newly injected into
            prompts and must not leak secrets

    Returns:
        Rendered text with an estimated token count <= max_tokens
    """
    red = redactor if redactor is not None else create_redactor()
    parts: list[str] = []
    remaining = max_tokens

    for row in ranked:
        text = red.redact(_render_skill(row)) or ""
        cost = _estimate_tokens(text)
        if cost > remaining:
            break
        parts.append(text)
        remaining -= cost

    return "".join(parts)


def cluster_dedupe(skills: Sequence[SkillIR]) -> list[SkillIR]:
    """Keep at most one skill per intent_cluster (correlated equilibrium)."""
    by_sig: dict[tuple, SkillIR] = {}
    for ir in skills:
        sig = signature(ir)
        existing = by_sig.get(sig)
        if existing is None or _relevance(ir) > _relevance(existing):
            by_sig[sig] = ir
    return list(by_sig.values())


def curate(
    pool: Sequence[SkillIR],
    *,
    k: int = 20,
    lam: float = 0.65,
    min_diversity_tau: float = 0.30,
) -> list[SkillIR]:
    """End-to-end curation: dedupe by cluster, then MMR-select up to k."""
    deduped = cluster_dedupe(pool)
    return mmr_select(deduped, k=k, lam=lam, min_diversity_tau=min_diversity_tau)


# ---- Drift monitor --------------------------------------------------------

@dataclass
class DriftMonitor:
    """Rolling-window drift detector per DESIGN.md §4.5.

    Each invocation reports a pass/fail. When the rolling pass-rate falls
    below `alarm_threshold`, the skill is quarantined.
    """
    window: int = 50
    alarm_threshold: float = 0.50
    _signals: dict[str, deque[int]] = field(default_factory=dict)
    _alarms: dict[str, int] = field(default_factory=dict)

    def record(self, skill_id: str, success: bool) -> None:
        q = self._signals.setdefault(skill_id, deque(maxlen=self.window))
        q.append(1 if success else 0)

    def pass_rate(self, skill_id: str) -> float:
        q = self._signals.get(skill_id)
        if not q:
            return 1.0
        return sum(q) / len(q)

    def is_quarantined(self, skill_id: str) -> bool:
        q = self._signals.get(skill_id)
        if not q or len(q) < self.window:
            return False
        rate = self.pass_rate(skill_id)
        if rate < self.alarm_threshold:
            self._alarms[skill_id] = self._alarms.get(skill_id, 0) + 1
            return True
        return False

    def alarms(self, skill_id: str) -> int:
        return self._alarms.get(skill_id, 0)
