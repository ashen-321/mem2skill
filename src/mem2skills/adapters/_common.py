"""Shared compiler helpers (DESIGN.md Phase γ)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional

from mem2skills.core.skill_ir import SkillIR


@dataclass
class CompiledArtefact:
    """Result of compiling a SkillIR for a particular framework."""

    framework: str
    filename: str
    content: str
    metadata: dict


def render_steps_as_markdown(ir: SkillIR) -> str:
    """Render `procedure.steps` as a numbered Markdown list."""
    lines: List[str] = []
    if ir.procedure.program:
        lines.append("```")
        lines.append(ir.procedure.program)
        lines.append("```")
        return "\n".join(lines)
    if not ir.procedure.steps:
        return ""
    for i, step in enumerate(ir.procedure.steps, start=1):
        if not isinstance(step, dict):
            continue
        tool = step.get("tool", "?")
        bits: List[str] = [f"{i}. **{tool}**"]
        args = step.get("args") or {}
        params = step.get("params") or {}
        for k, v in args.items():
            bits.append(f"`{k}={v!r}`")
        for k, p in params.items():
            bits.append(f"`{k}=${{{p}}}`")
        lines.append(" ".join(bits))
    return "\n".join(lines)


def parameters_to_jsonschema(ir: SkillIR) -> dict:
    """Convert IR parameters to a JSON Schema fragment."""
    type_map = {
        "string": "string",
        "integer": "integer",
        "number": "number",
        "boolean": "boolean",
        "path": "string",
        "json": "object",
        "enum": "string",
    }
    properties: dict = {}
    required: List[str] = []
    for name, spec in ir.parameters.items():
        prop: dict = {"type": type_map.get(spec.type, "string")}
        if spec.description:
            prop["description"] = spec.description
        if spec.enum:
            prop["enum"] = list(spec.enum)
        if spec.default is not None:
            prop["default"] = spec.default
        properties[name] = prop
        if spec.required:
            required.append(name)
    schema: dict = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return schema


def safe_filename(ir: SkillIR, ext: str) -> str:
    name = ir.name.replace("/", "-")
    return f"{name}{ext}"
