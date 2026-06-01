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
        optional = " *(optional)*" if step.get("optional") else ""
        bits: List[str] = [f"{i}. **{tool}**{optional}"]
        args = step.get("args") or {}
        params = step.get("params") or {}
        for k, v in args.items():
            bits.append(f"`{k}={v!r}`")
        for k, p in params.items():
            bits.append(f"`{k}=${{{p}}}`")
        lines.append(" ".join(bits))
        # Per-step enrichment (v0.20-dev): concrete sample values, exit
        # codes, error text — surfaces the captured content that bare
        # ${pN_*} placeholders hide.
        examples = step.get("examples") or {}
        if isinstance(examples, dict):
            for k, vs in examples.items():
                if not isinstance(vs, list) or not vs:
                    continue
                shown = ", ".join(f"`{v!r}`" for v in vs)
                lines.append(f"    - examples for `{k}`: {shown}")
        exit_codes = step.get("exit_codes") or []
        if isinstance(exit_codes, list) and exit_codes:
            lines.append(f"    - exit codes observed: {exit_codes}")
        errors = step.get("error_excerpts") or []
        if isinstance(errors, list) and errors:
            lines.append("    - errors observed:")
            for e in errors:
                lines.append(f"        - `{e}`")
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
