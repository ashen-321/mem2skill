"""Letta compiler — emits a tool function + core memory block."""

from __future__ import annotations

import ast
import json

from mem2skills.adapters._common import CompiledArtefact, parameters_to_jsonschema, safe_filename
from mem2skills.core.skill_ir import SkillIR

FRAMEWORK = "letta"


def compile(ir: SkillIR) -> CompiledArtefact:
    ir.validate()
    fn_name = ir.name.replace("-", "_")
    params = list(ir.parameters.keys())
    sig = ", ".join(params) if params else ""
    if ir.procedure.program:
        body_line = f"return {ir.procedure.program!r}"
    else:
        body_line = f"return {ir.procedure.steps!r}"

    schema = parameters_to_jsonschema(ir)
    memory_block = {
        "label": ir.name,
        "value": ir.description,
        "metadata": {"intent_cluster": ir.metadata.get("intent_cluster", "")},
    }
    src = (
        f'"""Auto-generated Letta tool for {ir.name}."""\n'
        f"\n"
        f"\n"
        f"def {fn_name}({sig}):\n"
        f'    """{ir.description}"""\n'
        f"    {body_line}\n"
        f"\n"
        f"\n"
        f"TOOL_SCHEMA = {json.dumps(schema, indent=4)}\n"
        f"\n"
        f"CORE_MEMORY_BLOCK = {json.dumps(memory_block, indent=4)}\n"
    )
    return CompiledArtefact(
        framework=FRAMEWORK,
        filename=safe_filename(ir, ".py"),
        content=src,
        metadata={"function": fn_name, "schema": schema},
    )


def validate(artefact: CompiledArtefact) -> bool:
    try:
        ast.parse(artefact.content)
    except SyntaxError:
        return False
    return "TOOL_SCHEMA" in artefact.content and "CORE_MEMORY_BLOCK" in artefact.content
