"""Integration tests for the five compilers (Phase 6)."""

import json

import pytest

from mem2skills.adapters import claude_code, crewai, langgraph, letta, mcp
from mem2skills.core.skill_ir import (
    ParamSpec,
    Procedure,
    Provenance,
    SkillIR,
)


def _ir() -> SkillIR:
    return SkillIR(
        name="incident-bisect",
        description="Bisect to a regressing commit using a failing test as the oracle.",
        procedure=Procedure(steps=[
            {"tool": "Bash", "args": {"command": "git status"}},
            {"tool": "Bash", "params": {"command": "p0_command"}},
        ]),
        provenance=Provenance(
            source_episodes=["ep-1", "ep-2"],
            induction_method="anti-unification",
            confidence=0.0,
        ),
        parameters={
            "failing_test": ParamSpec(type="path", required=True, description="Failing test path"),
        },
        preconditions=["git.is_clean_worktree()"],
        postconditions=["result.commit matches /^[0-9a-f]+$/"],
        metadata={"intent_cluster": "incident-bisect", "coverage": 0.9},
    )


COMPILERS = [
    ("claude_code", claude_code),
    ("mcp", mcp),
    ("langgraph", langgraph),
    ("crewai", crewai),
    ("letta", letta),
]


@pytest.mark.parametrize("name,mod", COMPILERS)
def test_compiles_and_validates(name, mod):
    ir = _ir()
    artefact = mod.compile(ir)
    assert artefact.framework == name
    assert mod.validate(artefact) is True


@pytest.mark.parametrize("name,mod", COMPILERS)
def test_deterministic(name, mod):
    a = mod.compile(_ir())
    b = mod.compile(_ir())
    assert a.content == b.content


def test_claude_code_frontmatter_round_trip():
    a = claude_code.compile(_ir())
    assert a.content.startswith("---\n")
    assert "name: incident-bisect" in a.content
    assert "## Procedure" in a.content


def test_claude_code_renders_first_class_examples_resources_traces():
    """When the IR carries first-class examples / resources / observed_traces,
    the SKILL.md must surface them as concrete content alongside the
    abstract prompt."""
    ir = _ir()
    ir.examples = {
        "p0_command": ["pytest tests/test_a.py", "pytest tests/test_b.py"]
    }
    ir.resources = ["/repo/test_a.py", "/repo/test_b.py"]
    ir.observed_traces = [["Bash", "Read", "Bash"], ["Bash", "Bash"]]
    a = claude_code.compile(ir)
    assert "## Examples" in a.content
    assert "pytest tests/test_a.py" in a.content
    assert "## Resources" in a.content
    assert "/repo/test_a.py" in a.content
    assert "## Tools observed" in a.content
    assert "Bash → Read → Bash" in a.content


def test_claude_code_legacy_metadata_fallback():
    """IRs synthesised before v0.20-dev still stash these fields in
    metadata. The compiler must fall back so old artefacts keep rendering."""
    ir = _ir()
    ir.metadata["examples"] = {"p0_command": ["pytest tests/test_a.py"]}
    ir.metadata["resources"] = ["/repo/test_a.py"]
    ir.metadata["tool_inventory"] = [["Bash", "Read"]]
    a = claude_code.compile(ir)
    assert "pytest tests/test_a.py" in a.content
    assert "/repo/test_a.py" in a.content
    assert "Bash → Read" in a.content


def test_claude_code_renders_per_step_enrichment():
    """Per-step examples / exit codes / errors must appear under
    ## Procedure so readers see concrete commands per step."""
    ir = SkillIR(
        name="lint-and-test",
        description="Lint then run tests.",
        procedure=Procedure(steps=[
            {
                "tool": "Bash",
                "params": {"command": "p0_command"},
                "examples": {"command": ["pytest tests/a.py", "pytest tests/b.py"]},
                "exit_codes": [0, 0],
            },
            {
                "tool": "WebFetch",
                "optional": True,
                "examples": {"url": ["https://example.com"]},
            },
        ]),
        provenance=Provenance(
            source_episodes=["ep-1", "ep-2"],
            induction_method="anti-unification",
            confidence=0.0,
        ),
    )
    a = claude_code.compile(ir)
    assert "pytest tests/a.py" in a.content
    assert "exit codes observed" in a.content
    assert "*(optional)*" in a.content


def test_mcp_jsonschema_valid():
    a = mcp.compile(_ir())
    spec = json.loads(a.content)
    assert spec["name"] == "incident-bisect"
    assert "failing_test" in spec["inputSchema"]["properties"]
    assert "failing_test" in spec["inputSchema"]["required"]


def test_langgraph_module_parses():
    a = langgraph.compile(_ir())
    assert "build_subgraph" in a.content
    assert "StateGraph" in a.content


def test_crewai_class_emitted():
    a = crewai.compile(_ir())
    assert "BaseTool" in a.content
    assert "IncidentBisectTool" in a.content


def test_letta_schema_emitted():
    a = letta.compile(_ir())
    assert "TOOL_SCHEMA" in a.content
    assert "CORE_MEMORY_BLOCK" in a.content
