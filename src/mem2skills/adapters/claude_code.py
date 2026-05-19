"""Claude Code SKILL.md compiler."""

from __future__ import annotations

import yaml

from mem2skills.adapters._common import (
    CompiledArtefact,
    render_steps_as_markdown,
    safe_filename,
)
from mem2skills.core.skill_ir import SkillIR

FRAMEWORK = "claude_code"


def compile(ir: SkillIR) -> CompiledArtefact:
    ir.validate()
    frontmatter = {
        "name": ir.name,
        "description": ir.description,
    }
    if ir.metadata.get("intent_cluster"):
        frontmatter["intent_cluster"] = ir.metadata["intent_cluster"]
    body_parts = []
    body_parts.append(f"# {ir.name}")
    body_parts.append("")
    body_parts.append(ir.description)
    if ir.preconditions:
        body_parts.append("\n## Preconditions\n")
        for c in ir.preconditions:
            body_parts.append(f"- `{c}`")
    if ir.parameters:
        body_parts.append("\n## Parameters\n")
        for name, spec in ir.parameters.items():
            req = " (required)" if spec.required else ""
            body_parts.append(f"- `{name}` ({spec.type}){req}")
    body_parts.append("\n## Procedure\n")
    body_parts.append(render_steps_as_markdown(ir))
    if ir.postconditions:
        body_parts.append("\n## Postconditions\n")
        for c in ir.postconditions:
            body_parts.append(f"- `{c}`")
    fm_text = yaml.safe_dump(frontmatter, sort_keys=True, default_flow_style=False).strip()
    content = f"---\n{fm_text}\n---\n\n" + "\n".join(body_parts) + "\n"
    return CompiledArtefact(
        framework=FRAMEWORK,
        filename=safe_filename(ir, "/SKILL.md"),
        content=content,
        metadata={"frontmatter": frontmatter},
    )


def validate(artefact: CompiledArtefact) -> bool:
    """Quick check that the SKILL.md parses back to YAML frontmatter + body."""
    if not artefact.content.startswith("---\n"):
        return False
    try:
        end = artefact.content.index("\n---\n", 4)
    except ValueError:
        return False
    fm_text = artefact.content[4:end]
    fm = yaml.safe_load(fm_text)
    return isinstance(fm, dict) and "name" in fm and "description" in fm
