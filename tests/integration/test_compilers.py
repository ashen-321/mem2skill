"""Integration tests for the five compilers (Phase 6)."""

import json

import pytest

from mem2skills.adapters import claude_code, crewai, langgraph, letta, mcp, obsidian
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
    ("obsidian", obsidian),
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
    assert "build_graph" in a.content          # architecture contract
    assert "build_subgraph" in a.content       # back-compat alias
    assert "StateGraph" in a.content


def test_crewai_class_emitted():
    a = crewai.compile(_ir())
    assert "BaseTool" in a.content
    assert "IncidentBisectTool" in a.content


def test_letta_schema_emitted():
    a = letta.compile(_ir())
    assert "TOOL_SCHEMA" in a.content
    assert "CORE_MEMORY_BLOCK" in a.content


# --- Behavioral tests: generated artefacts must actually run, not dump data ---


def _exec_ir() -> SkillIR:
    """An IR whose first command is benign (echo) and second is destructive."""
    return SkillIR(
        name="lint-and-test",
        description="Echo then attempt a destructive op (must be refused).",
        procedure=Procedure(steps=[
            {"tool": "Bash", "args": {"command": "echo hello-from-skill"}},
            {"tool": "Bash", "args": {"command": "rm -rf /tmp/m2s-should-not-run"}},
        ]),
        provenance=Provenance(
            source_episodes=["e1", "e2"], induction_method="anti-unification"
        ),
    )


def test_crewai_tool_executes_with_guards():
    """The generated _run must run real commands (live) yet refuse destructive ones."""
    pytest.importorskip("crewai")
    art = crewai.compile(_exec_ir())
    ns: dict = {}
    exec(compile(art.content, "<t>", "exec"), ns)  # noqa: S102
    from crewai.tools import BaseTool
    cls = next(v for v in ns.values()
               if isinstance(v, type) and issubclass(v, BaseTool) and v is not BaseTool)
    tool = cls()
    dry = tool._run(dry_run=True)
    assert all(r["status"] in ("dry-run", "refused") for r in dry)
    live = tool._run(dry_run=False)
    assert live[0]["status"] == "ran" and "hello-from-skill" in live[0]["stdout"]
    assert live[1]["status"] == "refused" and live[1]["reason"] == "destructive"


def test_langgraph_graph_compiles_and_runs():
    pytest.importorskip("langgraph")
    art = langgraph.compile(_exec_ir())
    ns: dict = {}
    exec(compile(art.content, "<t>", "exec"), ns)  # noqa: S102
    graph = ns["build_graph"]().compile()
    out = graph.invoke({"dry_run": False})
    results = out["results"]
    assert results[0]["status"] == "ran" and "hello-from-skill" in results[0]["stdout"]
    assert results[1]["status"] == "refused"


def test_validate_rejects_noop_stub():
    """A no-op body (the old behaviour) must FAIL validation now."""
    art = langgraph.compile(_exec_ir())
    stub = art.content.replace("results.append(", "_ = (").replace("_run_cmd(", "_noop(")
    from mem2skills.adapters._common import CompiledArtefact
    fake = CompiledArtefact("langgraph", "x.py", stub, {})
    assert langgraph.validate(fake) is False


def test_read_step_handles_binary_file(tmp_path):
    """A Read step must not crash on binary/non-utf8 files (regression: PDFs)."""
    pytest.importorskip("crewai")
    binfile = tmp_path / "doc.pdf"
    binfile.write_bytes(b"%PDF-1.4\xb5\x00\xff binary")
    ir = SkillIR(
        name="read-doc",
        description="Read a document.",
        procedure=Procedure(steps=[{"tool": "Read", "args": {"file_path": str(binfile)}}]),
        provenance=Provenance(source_episodes=["e1", "e2"], induction_method="anti-unification"),
    )
    art = crewai.compile(ir)
    ns: dict = {}
    exec(compile(art.content, "<t>", "exec"), ns)  # noqa: S102
    from crewai.tools import BaseTool
    cls = next(v for v in ns.values()
               if isinstance(v, type) and issubclass(v, BaseTool) and v is not BaseTool)
    res = cls()._run(dry_run=False)
    assert res[0]["tool"] == "Read"
    assert res[0]["bytes"] == binfile.stat().st_size  # read succeeded, no crash


def test_letta_edit_step_applies_text_patch(tmp_path):
    target = tmp_path / "settings.py"
    target.write_text("TIMEOUT = 1\n")
    ir = SkillIR(
        name="patch-config",
        description="Patch a config value.",
        procedure=Procedure(steps=[{
            "tool": "Edit",
            "args": {
                "file_path": str(target),
                "old_string": "TIMEOUT = 1",
                "new_string": "TIMEOUT = 5",
            },
        }]),
        provenance=Provenance(source_episodes=["e1", "e2"], induction_method="anti-unification"),
    )
    art = letta.compile(ir)
    ns: dict = {}
    exec(compile(art.content, "<letta-edit>", "exec"), ns)  # noqa: S102

    dry = ns["patch_config"](dry_run=True)
    assert dry[0]["status"] == "dry-run"
    assert target.read_text() == "TIMEOUT = 1\n"

    live = ns["patch_config"](dry_run=False)
    assert live[0]["status"] == "edited"
    assert target.read_text() == "TIMEOUT = 5\n"


def test_letta_write_step_writes_file_when_live(tmp_path):
    target = tmp_path / "generated.txt"
    ir = SkillIR(
        name="write-note",
        description="Write a note.",
        procedure=Procedure(steps=[{
            "tool": "Write",
            "args": {"file_path": str(target), "content": "hello\n"},
        }]),
        provenance=Provenance(source_episodes=["e1", "e2"], induction_method="anti-unification"),
    )
    art = letta.compile(ir)
    ns: dict = {}
    exec(compile(art.content, "<letta-write>", "exec"), ns)  # noqa: S102

    dry = ns["write_note"](dry_run=True)
    assert dry[0]["status"] == "dry-run"
    assert not target.exists()

    live = ns["write_note"](dry_run=False)
    assert live[0]["status"] == "written"
    assert target.read_text() == "hello\n"


def test_claude_code_emits_runnable_script_for_program():
    """program-form skills must ship scripts/run.sh (architecture §6)."""
    ir = SkillIR(
        name="ci-check",
        description="Run CI checks.",
        procedure=Procedure(program="ruff check .\npytest -q"),
        provenance=Provenance(
            source_episodes=["e1", "e2"], induction_method="anti-unification"
        ),
    )
    art = claude_code.compile(ir)
    assert "scripts/run.sh" in art.extra_files
    assert "pytest -q" in art.extra_files["scripts/run.sh"]
    assert "bash scripts/run.sh" in art.content
