"""LangGraph compiler — emits a Python module defining a runnable StateGraph.

The generated node *executes* the skill's steps through the guarded `_run_cmd`
dispatcher (dry_run by default) and writes the results into graph state — it is
not an inert data dump. Exports `build_graph()` per the architecture contract
(with a `build_subgraph` back-compat alias).
"""

from __future__ import annotations

import ast

from mem2skills.adapters._common import (
    CompiledArtefact,
    EXEC_PREAMBLE,
    render_executable_steps,
    safe_filename,
)
from mem2skills.core.skill_ir import SkillIR

FRAMEWORK = "langgraph"


def compile(ir: SkillIR) -> CompiledArtefact:
    ir.validate()
    fn_name = ir.name.replace("-", "_")
    params = list(ir.parameters.keys())
    # Node signature: state first, then skill params + execution guards.
    extra = params + ["dry_run", "allow_network"]
    kw_defaults = [f"{p}=None" for p in params] + ["dry_run=True", "allow_network=False"]
    body = render_executable_steps(ir, indent="    ")
    upper = fn_name.upper()
    requires_net = "True" if ir.requires_network else "False"
    src = (
        f'"""Auto-generated LangGraph node for {ir.name} (guarded execution)."""\n'
        f"\n"
        f"from langgraph.graph import StateGraph\n"
        f"\n"
        f"{EXEC_PREAMBLE}\n"
        f"\n"
        f"def {fn_name}(state):\n"
        f'    """{ir.description}"""\n'
        f"    results = []\n"
        f"    dry_run = state.get('dry_run', True)\n"
        f"    allow_network = state.get('allow_network', {requires_net})\n"
        + "".join(f"    {p} = state.get({p!r})\n" for p in params)
        + f"{body}\n"
        f"    out = dict(state)\n"
        f"    out['results'] = results\n"
        f"    return out\n"
        f"\n"
        f"\n"
        f"def build_graph():\n"
        f"    sg = StateGraph(dict)\n"
        f"    sg.add_node({upper!r}, {fn_name})\n"
        f"    sg.set_entry_point({upper!r})\n"
        f"    sg.set_finish_point({upper!r})\n"
        f"    return sg\n"
        f"\n"
        f"\n"
        f"# Back-compat alias (pre-v0.20 callers expected build_subgraph).\n"
        f"build_subgraph = build_graph\n"
    )
    return CompiledArtefact(
        framework=FRAMEWORK,
        filename=safe_filename(ir, ".py"),
        content=src,
        metadata={"function": fn_name},
    )


def validate(artefact: CompiledArtefact) -> bool:
    """Validate the artefact: it must parse, expose build_graph, carry a real
    executable body, and — when langgraph is installed — compile the graph."""
    try:
        tree = ast.parse(artefact.content)
    except SyntaxError:
        return False
    if "def build_graph" not in artefact.content:
        return False
    # Non-triviality: the node must actually do work, not just return state.
    if "_run_cmd(" not in artefact.content and "results.append(" not in artefact.content:
        return False
    try:  # Strong check when the framework is available.
        import langgraph  # noqa: F401
    except ImportError:
        return True
    ns: dict = {}
    try:
        exec(compile_src(artefact.content), ns)  # noqa: S102
        ns["build_graph"]().compile()
    except Exception:
        return False
    return True


def compile_src(src: str):
    """Compile source to a code object (indirection keeps `compile` name clear)."""
    import builtins

    return builtins.compile(src, "<generated-langgraph>", "exec")
