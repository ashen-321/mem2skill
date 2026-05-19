"""CrewAI compiler — emits a Python module defining a BaseTool subclass."""

from __future__ import annotations

import ast

from mem2skills.adapters._common import CompiledArtefact, safe_filename
from mem2skills.core.skill_ir import SkillIR

FRAMEWORK = "crewai"


def compile(ir: SkillIR) -> CompiledArtefact:
    ir.validate()
    cls_name = "".join(p.title() for p in ir.name.split("-")) + "Tool"
    params = list(ir.parameters.keys())
    arg_sig = ", ".join(["self"] + [f"{p}=None" for p in params]) if params else "self"
    if ir.procedure.program:
        run_body = f"return {ir.procedure.program!r}"
    else:
        run_body = f"return {ir.procedure.steps!r}"
    src = (
        f'"""Auto-generated CrewAI tool for {ir.name}."""\n'
        f"\n"
        f"from crewai.tools import BaseTool\n"
        f"\n"
        f"\n"
        f"class {cls_name}(BaseTool):\n"
        f"    name: str = {ir.name!r}\n"
        f"    description: str = {ir.description!r}\n"
        f"\n"
        f"    def _run({arg_sig}):\n"
        f"        {run_body}\n"
    )
    return CompiledArtefact(
        framework=FRAMEWORK,
        filename=safe_filename(ir, ".py"),
        content=src,
        metadata={"class": cls_name},
    )


def validate(artefact: CompiledArtefact) -> bool:
    try:
        tree = ast.parse(artefact.content)
    except SyntaxError:
        return False
    classes = [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]
    if not classes:
        return False
    return any("Tool" in c.name for c in classes)
