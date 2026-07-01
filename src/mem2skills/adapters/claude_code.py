"""Claude Code SKILL.md compiler."""

from __future__ import annotations

import yaml  # type: ignore[import-untyped]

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
    # For program-form skills, ship a runnable script (architecture §6:
    # "scripts/ if program") and point the body at it.
    extra_files: dict = {}
    if ir.procedure.program:
        script = "#!/usr/bin/env bash\nset -euo pipefail\n\n" + ir.procedure.program + "\n"
        extra_files["scripts/run.sh"] = script
        body_parts.append(
            "\nRun the captured procedure directly:\n\n"
            "```bash\nbash scripts/run.sh\n```\n"
        )
    # Prefer first-class IR fields; fall back to legacy metadata keys so
    # IRs synthesised before v0.20-dev still render their concrete content.
    examples = ir.examples or ir.metadata.get("examples") or {}
    if isinstance(examples, dict) and examples:
        body_parts.append("\n## Examples\n")
        body_parts.append(
            "Concrete values observed for each parameter across the source "
            "episodes — useful as starter inputs:\n"
        )
        for pname in sorted(examples):
            samples = examples[pname]
            if not isinstance(samples, list):
                continue
            body_parts.append(f"- `{pname}`:")
            for s in samples:
                body_parts.append(f"    - `{s}`")
    resources = ir.resources or ir.metadata.get("resources") or []
    if isinstance(resources, list) and resources:
        body_parts.append("\n## Resources\n")
        body_parts.append(
            "Files and paths referenced by the source episodes:\n"
        )
        for r in resources:
            body_parts.append(f"- `{r}`")
    inventory = ir.observed_traces or ir.metadata.get("tool_inventory") or []
    if isinstance(inventory, list) and inventory:
        body_parts.append("\n## Tools observed\n")
        body_parts.append(
            "Full tool sequences from up to three source episodes "
            "(broader than the anti-unified `steps:` skeleton):\n"
        )
        for i, seq in enumerate(inventory, start=1):
            if isinstance(seq, list):
                body_parts.append(f"{i}. {' → '.join(str(t) for t in seq)}")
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
        extra_files=extra_files,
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
