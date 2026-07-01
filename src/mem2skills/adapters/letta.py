"""Letta compiler — emits a tool function + core memory block."""

from __future__ import annotations

import ast
import json

from mem2skills.adapters._common import (
    CompiledArtefact,
    EXEC_PREAMBLE,
    parameters_to_jsonschema,
    render_executable_steps,
    safe_filename,
)
from mem2skills.core.skill_ir import SkillIR

FRAMEWORK = "letta"


def compile(ir: SkillIR) -> CompiledArtefact:
    ir.validate()
    fn_name = ir.name.replace("-", "_")
    params = list(ir.parameters.keys())
    sig = ", ".join(
        params + ["dry_run=True", "allow_network=None"]
    ) if params else "dry_run=True, allow_network=None"
    body = render_executable_steps(ir, indent="    ")
    requires_net = "True" if ir.requires_network else "False"

    schema = parameters_to_jsonschema(ir)
    memory_block = {
        "label": ir.name,
        "value": ir.description,
        "metadata": {"intent_cluster": ir.metadata.get("intent_cluster", "")},
    }
    src = (
        f'"""Auto-generated Letta tool for {ir.name} (guarded execution)."""\n'
        f"\n"
        f"{EXEC_PREAMBLE}\n"
        f"\n"
        f"def {fn_name}({sig}):\n"
        f'    """{ir.description}"""\n'
        f"    results = []\n"
        f"    if allow_network is None:\n"
        f"        allow_network = {requires_net}\n"
        f"{body}\n"
        f"    return results\n"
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
    if not ("TOOL_SCHEMA" in artefact.content and "CORE_MEMORY_BLOCK" in artefact.content):
        return False
    # Non-triviality: the tool function must execute, not return a literal.
    return "_run_cmd(" in artefact.content or "results.append(" in artefact.content
