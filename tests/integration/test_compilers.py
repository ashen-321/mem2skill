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
