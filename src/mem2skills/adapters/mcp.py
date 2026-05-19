"""MCP tool spec compiler — emits a JSON Schema-compliant tool definition."""

from __future__ import annotations

import json

from mem2skills.adapters._common import CompiledArtefact, parameters_to_jsonschema, safe_filename
from mem2skills.core.skill_ir import SkillIR

FRAMEWORK = "mcp"


def compile(ir: SkillIR) -> CompiledArtefact:
    ir.validate()
    spec = {
        "name": ir.name,
        "description": ir.description,
        "inputSchema": parameters_to_jsonschema(ir),
        "metadata": {
            "intent_cluster": ir.metadata.get("intent_cluster", ""),
            "confidence": ir.provenance.confidence,
        },
    }
    content = json.dumps(spec, indent=2, sort_keys=True) + "\n"
    return CompiledArtefact(
        framework=FRAMEWORK,
        filename=safe_filename(ir, ".mcp.json"),
        content=content,
        metadata={"spec": spec},
    )


def validate(artefact: CompiledArtefact) -> bool:
    try:
        spec = json.loads(artefact.content)
    except json.JSONDecodeError:
        return False
    if "name" not in spec or "description" not in spec:
        return False
    schema = spec.get("inputSchema")
    return isinstance(schema, dict) and schema.get("type") == "object"
