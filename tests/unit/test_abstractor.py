"""Unit tests for Stage 2 (Abstract): anti-unification → SkillIR."""

from typing import List

import pytest

from mem2skills.core.abstractor import abstract_cluster, cluster_label
from mem2skills.core.anti_unify import anti_unify
from mem2skills.core.episode import EpisodeBundle, ToolCallRecord
from mem2skills.core.program_induction import maybe_induce_program


def _bundle(eid: str, intent: str, tool_calls: List[ToolCallRecord], signal="exit_zero") -> EpisodeBundle:
    return EpisodeBundle(
        episode_id=eid,
        session_id=eid + "-s",
        project_name="proj",
        task_intent=intent,
        observable_outcome="done",
        success_signal=signal,
        tool_calls=tool_calls,
    )


class TestAntiUnification:
    def test_constants_preserved_param_extracted(self):
        b1 = _bundle("e1", "bisect commit", [
            ToolCallRecord(tool="Bash", args={"command": "git status"}, seq=0),
            ToolCallRecord(tool="Bash", args={"command": "git bisect start"}, seq=1),
            ToolCallRecord(tool="Bash", args={"command": "pytest tests/test_a.py"}, seq=2),
        ])
        b2 = _bundle("e2", "bisect commit", [
            ToolCallRecord(tool="Bash", args={"command": "git status"}, seq=0),
            ToolCallRecord(tool="Bash", args={"command": "git bisect start"}, seq=1),
            ToolCallRecord(tool="Bash", args={"command": "pytest tests/test_b.py"}, seq=2),
        ])
        trace = anti_unify([b1, b2])
        assert trace is not None
        assert len(trace.steps) == 3
        # First two commands are constants; third diverges → parameterised
        assert trace.steps[0].args.get("command") == "git status"
        assert trace.steps[1].args.get("command") == "git bisect start"
        assert "command" in trace.steps[2].params

    def test_no_common_skeleton(self):
        b1 = _bundle("e1", "x", [ToolCallRecord(tool="Bash", args={"command": "ls"}, seq=0)])
        b2 = _bundle("e2", "x", [ToolCallRecord(tool="Read", args={"path": "/a"}, seq=0)])
        assert anti_unify([b1, b2]) is None

    def test_single_episode_returns_none(self):
        b = _bundle("e1", "x", [ToolCallRecord(tool="Bash", args={"command": "ls"}, seq=0)])
        assert anti_unify([b]) is None


class TestProgramInduction:
    def test_pure_bash_yields_program(self):
        b1 = _bundle("e1", "lint and test", [
            ToolCallRecord(tool="Bash", args={"command": "ruff check src/"}, seq=0),
            ToolCallRecord(tool="Bash", args={"command": "pytest tests/test_x.py"}, seq=1),
        ])
        b2 = _bundle("e2", "lint and test", [
            ToolCallRecord(tool="Bash", args={"command": "ruff check src/"}, seq=0),
            ToolCallRecord(tool="Bash", args={"command": "pytest tests/test_y.py"}, seq=1),
        ])
        trace = anti_unify([b1, b2])
        prog = maybe_induce_program(trace)
        assert prog is not None
        assert "ruff check src/" in prog
        assert "${" in prog  # parameterised pytest target

    def test_mixed_tools_no_program(self):
        b1 = _bundle("e1", "x", [
            ToolCallRecord(tool="Bash", args={"command": "ls"}, seq=0),
            ToolCallRecord(tool="Read", args={"path": "/a"}, seq=1),
            ToolCallRecord(tool="Edit", args={"file": "/a"}, seq=2),
        ])
        b2 = _bundle("e2", "x", [
            ToolCallRecord(tool="Bash", args={"command": "ls"}, seq=0),
            ToolCallRecord(tool="Read", args={"path": "/b"}, seq=1),
            ToolCallRecord(tool="Edit", args={"file": "/b"}, seq=2),
        ])
        trace = anti_unify([b1, b2])
        assert maybe_induce_program(trace) is None


class TestAbstractCluster:
    def test_emits_valid_skill_ir(self):
        b1 = _bundle("e1", "investigate failing test in checkout flow", [
            ToolCallRecord(tool="Bash", args={"command": "git status"}, seq=0),
            ToolCallRecord(tool="Read", args={"path": "/repo/test_a.py"}, seq=1),
            ToolCallRecord(tool="Bash", args={"command": "pytest tests/test_a.py"}, seq=2),
        ], signal="tests_passed")
        b2 = _bundle("e2", "investigate failing test in payment flow", [
            ToolCallRecord(tool="Bash", args={"command": "git status"}, seq=0),
            ToolCallRecord(tool="Read", args={"path": "/repo/test_b.py"}, seq=1),
            ToolCallRecord(tool="Bash", args={"command": "pytest tests/test_b.py"}, seq=2),
        ], signal="tests_passed")
        ir = abstract_cluster([b1, b2])
        assert ir is not None
        ir.validate()
        assert ir.provenance.induction_method == "anti-unification"
        assert ir.metadata["cluster_size"] == 2
        assert ir.parameters  # at least one parameter extracted
        assert "exit_code.zero" in ir.postconditions

    def test_cluster_label_kebab(self):
        b1 = _bundle("e1", "Bisect failing regression test", [])
        b2 = _bundle("e2", "Bisect failing regression test", [])
        label = cluster_label([b1, b2])
        assert "-" in label or label.isalnum()
        assert label == label.lower()
