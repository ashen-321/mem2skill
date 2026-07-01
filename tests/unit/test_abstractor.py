"""Unit tests for Stage 2 (Abstract): anti-unification -> SkillIR."""


from mem2skills.core.abstractor import abstract_cluster, abstract_memory_pattern, cluster_label
from mem2skills.core.anti_unify import anti_unify
from mem2skills.core.episode import EpisodeBundle, ToolCallRecord
from mem2skills.core.program_induction import maybe_induce_program


def _bundle(
    eid: str,
    intent: str,
    tool_calls: list[ToolCallRecord],
    signal: str = "exit_zero",
) -> EpisodeBundle:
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

    def test_single_episode_yields_trace2skill(self):
        """Single-episode rich traces are now allowed: they produce a
        verbatim AbstractedTrace with literal args and zero parameters."""
        b = _bundle("e1", "x", [
            ToolCallRecord(tool="Bash", args={"command": "ls"}, seq=0),
            ToolCallRecord(tool="Read", args={"file_path": "/repo/x.py"}, seq=1),
        ])
        trace = anti_unify([b])
        assert trace is not None
        assert trace.parameters == {}
        assert [s.tool for s in trace.steps] == ["Bash", "Read"]
        assert trace.steps[0].args == {"command": "ls"}
        assert all(not s.optional for s in trace.steps)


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

    def test_degenerate_param_only_program_rejected(self):
        """A program that's purely ``${param}`` substitution carries no
        captured content — fall back to ``steps:`` so the tool / param
        mapping at least remains visible."""
        b1 = _bundle("e1", "review code", [
            ToolCallRecord(tool="Bash", args={"command": "ruff check src/"}, seq=0),
        ])
        b2 = _bundle("e2", "review code", [
            ToolCallRecord(tool="Bash", args={"command": "mypy src/"}, seq=0),
        ])
        trace = anti_unify([b1, b2])
        assert trace is not None
        # The single command varies → entirely parameterised → degenerate.
        assert maybe_induce_program(trace) is None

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
    def test_memory_pattern_emits_valid_ir(self):
        ir = abstract_memory_pattern(
            pattern_id="abc123",
            description="## Flaky pytest workflow\n\nWhen tests are flaky, reproduce with pytest --maxfail=1 before editing.",
            memory_entry_ids=["1", "2"],
            score=0.82,
            frequency=2,
        )

        ir.validate()
        assert ir.metadata["source_type"] == "memory"
        assert ir.provenance.source_episodes == ["1", "2"]
        assert ir.procedure.steps[0]["tool"] == "Memory"
        assert "pytest --maxfail=1" in ir.description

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

    def test_first_class_examples_resources_observed_traces(self):
        """The IR must surface concrete content from source episodes as
        first-class fields (examples / resources / observed_traces) so the
        rendered SKILL.md carries real commands and paths — not just an
        abstract prompt."""
        b1 = _bundle("e1", "investigate failing test in checkout flow", [
            ToolCallRecord(tool="Bash", args={"command": "git status"}, seq=0),
            ToolCallRecord(tool="Read", args={"file_path": "/repo/test_a.py"}, seq=1),
            ToolCallRecord(tool="Bash", args={"command": "pytest tests/test_a.py"}, seq=2),
        ])
        b2 = _bundle("e2", "investigate failing test in payment flow", [
            ToolCallRecord(tool="Bash", args={"command": "git status"}, seq=0),
            ToolCallRecord(tool="Read", args={"file_path": "/repo/test_b.py"}, seq=1),
            ToolCallRecord(tool="Bash", args={"command": "pytest tests/test_b.py"}, seq=2),
        ])
        ir = abstract_cluster([b1, b2])
        assert ir is not None
        # examples: the diverging args show up as concrete sample lists
        assert ir.examples
        flat = sum((list(v) for v in ir.examples.values()), [])
        assert any("pytest tests/test_a.py" in str(s) for s in flat)
        assert any("pytest tests/test_b.py" in str(s) for s in flat)
        # resources: file paths read in the source episodes
        assert "/repo/test_a.py" in ir.resources
        assert "/repo/test_b.py" in ir.resources
        # observed_traces: per-episode sequences
        assert ["Bash", "Read", "Bash"] in ir.observed_traces

    def test_steps_carry_per_step_examples(self):
        """Each parameterised step must carry concrete sample values for
        its varying args — replaces the opaque ``${pN_command}``."""
        b1 = _bundle("e1", "lint and test", [
            ToolCallRecord(tool="Read", args={"file_path": "/repo/a.py"}, seq=0),
            ToolCallRecord(tool="Bash", args={"command": "pytest tests/a.py"}, seq=1),
        ])
        b2 = _bundle("e2", "lint and test", [
            ToolCallRecord(tool="Read", args={"file_path": "/repo/b.py"}, seq=0),
            ToolCallRecord(tool="Bash", args={"command": "pytest tests/b.py"}, seq=1),
        ])
        ir = abstract_cluster([b1, b2])
        assert ir is not None
        assert ir.procedure.steps  # not the program form
        bash_step = next(s for s in ir.procedure.steps if s.get("tool") == "Bash")
        assert bash_step.get("examples", {}).get("command")
        assert any("pytest tests/a.py" in str(v)
                   for v in bash_step["examples"]["command"])

    def test_optional_steps_for_episode_unique_tools(self):
        """Tools that appear in only one episode must survive as optional
        steps so unique MCP / WebFetch / Agent calls aren't lost."""
        b1 = _bundle("e1", "review code", [
            ToolCallRecord(tool="Bash", args={"command": "git status"}, seq=0),
            ToolCallRecord(tool="WebFetch", args={"url": "https://x"}, seq=1),
            ToolCallRecord(tool="Bash", args={"command": "pytest"}, seq=2),
        ])
        b2 = _bundle("e2", "review code", [
            ToolCallRecord(tool="Bash", args={"command": "git status"}, seq=0),
            ToolCallRecord(tool="Bash", args={"command": "pytest"}, seq=1),
        ])
        ir = abstract_cluster([b1, b2])
        assert ir is not None
        assert ir.procedure.steps
        optional_tools = [
            s.get("tool") for s in ir.procedure.steps if s.get("optional")
        ]
        assert "WebFetch" in optional_tools

    def test_single_episode_emits_trace2skill_ir(self):
        """A single rich episode now produces an IR with literal args
        (no parameters) and induction_method='trace2skill'."""
        b = _bundle("e1", "deploy service", [
            ToolCallRecord(tool="Bash", args={"command": "make build"}, seq=0),
            ToolCallRecord(tool="Bash", args={"command": "make deploy"}, seq=1),
        ])
        ir = abstract_cluster([b])
        assert ir is not None
        assert ir.provenance.induction_method == "trace2skill"
        assert ir.parameters == {}  # no anti-unification → no parameters
        # Either steps with literal args, or program form with literals.
        if ir.procedure.steps:
            cmds = [s.get("args", {}).get("command") for s in ir.procedure.steps]
            assert "make build" in cmds and "make deploy" in cmds
        else:
            assert "make build" in (ir.procedure.program or "")

    def test_cluster_label_kebab(self):
        b1 = _bundle("e1", "Bisect failing regression test", [])
        b2 = _bundle("e2", "Bisect failing regression test", [])
        label = cluster_label([b1, b2])
        assert "-" in label or label.isalnum()
        assert label == label.lower()

    def test_low_value_cluster_filtered(self):
        """Pure navigation/trivial-shell clusters should not become skills."""
        b1 = _bundle("e1", "look around project", [
            ToolCallRecord(tool="Bash", args={"command": "ls"}, seq=0),
            ToolCallRecord(tool="Bash", args={"command": "pwd"}, seq=1),
            ToolCallRecord(tool="Read", args={"file_path": "/repo/README.md"}, seq=2),
        ])
        b2 = _bundle("e2", "look around project", [
            ToolCallRecord(tool="Bash", args={"command": "dir"}, seq=0),
            ToolCallRecord(tool="Bash", args={"command": "pwd"}, seq=1),
            ToolCallRecord(tool="Read", args={"file_path": "/repo/README.md"}, seq=2),
        ])
        assert abstract_cluster([b1, b2]) is None

    def test_high_value_test_cluster_survives_filter(self):
        """Test/build/debugging commands remain eligible even with only basic tools."""
        b1 = _bundle("e1", "run checks", [
            ToolCallRecord(tool="Bash", args={"command": "ruff check src/"}, seq=0),
            ToolCallRecord(tool="Bash", args={"command": "pytest tests/test_a.py"}, seq=1),
        ], signal="tests_passed")
        b2 = _bundle("e2", "run checks", [
            ToolCallRecord(tool="Bash", args={"command": "ruff check src/"}, seq=0),
            ToolCallRecord(tool="Bash", args={"command": "pytest tests/test_b.py"}, seq=1),
        ], signal="tests_passed")
        ir = abstract_cluster([b1, b2])
        assert ir is not None
        assert ir.metadata["skill_value"] >= 0.55
