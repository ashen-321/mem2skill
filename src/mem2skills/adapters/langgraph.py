"""LangGraph compiler — emits a Python module defining a StateGraph subgraph."""

from __future__ import annotations

import ast

from mem2skills.adapters._common import CompiledArtefact, safe_filename
from mem2skills.core.skill_ir import SkillIR

FRAMEWORK = "langgraph"


def compile(ir: SkillIR) -> CompiledArtefact:
    ir.validate()
    fn_name = ir.name.replace("-", "_")
    params = list(ir.parameters.keys())
    sig = ", ".join(["state"] + params) if params else "state"
    if ir.procedure.program:
        proc_line = f"out['program'] = {ir.procedure.program!r}"
    else:
        proc_line = f"out['steps'] = {ir.procedure.steps!r}"
    upper = fn_name.upper()
    src = (
        f'"""Auto-generated LangGraph subgraph for {ir.name}."""\n'
        f"\n"
        f"from langgraph.graph import StateGraph\n"
        f"\n"
        f"\n"
        f"def {fn_name}({sig}):\n"
        f'    """{ir.description}"""\n'
        f"    out = dict(state)\n"
        f"    {proc_line}\n"
        f"    return out\n"
        f"\n"
        f"\n"
        f"def build_subgraph():\n"
        f"    sg = StateGraph(dict)\n"
        f"    sg.add_node({upper!r}, {fn_name})\n"
        f"    sg.set_entry_point({upper!r})\n"
        f"    sg.set_finish_point({upper!r})\n"
        f"    return sg\n"
    )
    return CompiledArtefact(
        framework=FRAMEWORK,
        filename=safe_filename(ir, ".py"),
        content=src,
        metadata={"function": fn_name},
    )


def validate(artefact: CompiledArtefact) -> bool:
    try:
        ast.parse(artefact.content)
    except SyntaxError:
        return False
    return "def build_subgraph" in artefact.content
