"""Unit tests for Stage 5 curator + drift monitor."""

import pytest

from mem2skills.core.curator import (
    DriftMonitor,
    cluster_dedupe,
    curate,
    mmr_select,
    render_context,
)
from mem2skills.core.skill_ir import (
    Procedure,
    Provenance,
    SkillIR,
    Verification,
)


def _ir(name: str, *, cluster: str, rlvr: float, game: float, params: list[str] = None) -> SkillIR:
    return SkillIR(
        name=name,
        description=f"skill {name}",
        procedure=Procedure(steps=[{"tool": "Bash", "args": {"command": "echo " + name}}]),
        provenance=Provenance(
            source_episodes=[f"ep-{name}"],
            induction_method="anti-unification",
            confidence=0.0,
        ),
        verification=Verification(rlvr_pass_rate=rlvr, prover_verifier_score=game),
        metadata={"intent_cluster": cluster, "coverage": 0.7},
    )


class TestMMR:
    def test_picks_high_relevance(self):
        a = _ir("alpha", cluster="A", rlvr=0.9, game=0.9)
        b = _ir("beta", cluster="B", rlvr=0.2, game=0.2)
        result = mmr_select([a, b], k=2)
        assert result[0].name == "alpha"

    def test_redundant_skipped(self):
        # two skills in same cluster with identical params → highly similar
        a = _ir("alpha", cluster="A", rlvr=0.9, game=0.9)
        b = _ir("beta", cluster="A", rlvr=0.9, game=0.9)
        result = mmr_select([a, b], k=5, min_diversity_tau=0.05)
        assert len(result) == 1

    def test_caps_at_k(self):
        skills = [_ir(f"s{i}", cluster=f"c{i}", rlvr=0.5 + i * 0.05, game=0.5) for i in range(10)]
        assert len(mmr_select(skills, k=3)) == 3


class TestDedupe:
    def test_keeps_best_per_cluster(self):
        a = _ir("alpha", cluster="A", rlvr=0.5, game=0.5)
        b = _ir("beta", cluster="A", rlvr=0.9, game=0.9)
        c = _ir("gamma", cluster="B", rlvr=0.6, game=0.6)
        result = cluster_dedupe([a, b, c])
        names = {ir.name for ir in result}
        assert "beta" in names
        assert "gamma" in names
        assert "alpha" not in names


class TestCurate:
    def test_pipeline(self):
        skills = [
            _ir("alpha", cluster="A", rlvr=0.9, game=0.9),
            _ir("alpha-dup", cluster="A", rlvr=0.7, game=0.7),
            _ir("beta", cluster="B", rlvr=0.8, game=0.8),
            _ir("gamma", cluster="C", rlvr=0.4, game=0.4),
        ]
        result = curate(skills, k=10)
        names = {ir.name for ir in result}
        assert "alpha-dup" not in names
        assert "alpha" in names


def _row(name: str, description: str) -> dict:
    return {"skill_id": name, "skill_name": name, "display_name": name,
            "description": description}


@pytest.mark.unit
class TestRenderContext:
    def test_budget_never_exceeded(self):
        rows = [_row(f"skill-{i}", "word " * 200) for i in range(10)]
        out = render_context(rows, max_tokens=100)
        assert len(out) // 4 <= 100

    def test_breaks_on_first_overflow(self):
        rows = [
            _row("small-first", "tiny"),
            _row("huge-second", "big " * 500),
            _row("small-third", "tiny"),
        ]
        out = render_context(rows, max_tokens=100)
        assert "small-first" in out
        assert "huge-second" not in out
        # Break-on-overflow, not skip-and-continue: the later small item that
        # would have fit must be excluded so output stays a prefix.
        assert "small-third" not in out

    def test_empty_input(self):
        assert render_context([]) == ""

    def test_prefix_property(self):
        rows = [_row(f"skill-{i}", "word " * 20) for i in range(6)]
        small = render_context(rows, max_tokens=40)
        large = render_context(rows, max_tokens=400)
        assert large.startswith(small)

    def test_secret_is_redacted(self):
        secret = "ghp_" + "a" * 36
        out = render_context([_row("leaky", f"token is {secret}")], max_tokens=500)
        assert secret not in out
        assert "[REDACTED]" in out

    def test_trial_candidate_is_disclosed(self):
        """A staged skill reached the block through a trial slot, not on merit."""
        row = {**_row("explorer", "try this"), "state": "staged"}
        assert "_(unverified trial candidate)_" in render_context([row], max_tokens=500)

    def test_promoted_skill_renders_unchanged(self):
        """The switch-off shape: an active skill's block is byte-identical."""
        active = render_context([{**_row("earned", "do this"), "state": "active"}])
        assert active == "## earned\ndo this\n\n"
        assert active == render_context([_row("earned", "do this")])


@pytest.mark.unit
class TestDriftMonitor:
    def test_no_quarantine_under_window(self):
        m = DriftMonitor(window=10, alarm_threshold=0.5)
        for _ in range(5):
            m.record("s1", success=False)
        assert m.is_quarantined("s1") is False  # window not full

    def test_quarantine_when_below_threshold(self):
        m = DriftMonitor(window=10, alarm_threshold=0.5)
        for i in range(10):
            m.record("s1", success=(i < 3))  # 3/10 pass
        assert m.is_quarantined("s1") is True
        assert m.alarms("s1") >= 1

    def test_no_quarantine_when_healthy(self):
        m = DriftMonitor(window=10, alarm_threshold=0.5)
        for _ in range(10):
            m.record("s1", success=True)
        assert m.is_quarantined("s1") is False

    def test_pass_rate(self):
        m = DriftMonitor(window=4)
        for s in [True, True, False, True]:
            m.record("s1", success=s)
        assert m.pass_rate("s1") == 0.75
