"""CrewAI compiler — emits a runnable BaseTool subclass.

The generated `_run` *executes* the skill's steps through the guarded `_run_cmd`
dispatcher (dry_run by default) and returns the collected results — it is not a
literal dump of the procedure data.
"""

from __future__ import annotations

import ast

from mem2skills.adapters._common import (
    EXEC_PREAMBLE,
    CompiledArtefact,
    render_executable_steps,
    safe_filename,
)
from mem2skills.core.skill_ir import SkillIR

FRAMEWORK = "crewai"


def compile(ir: SkillIR) -> CompiledArtefact:
    ir.validate()
    cls_name = "".join(p.title() for p in ir.name.split("-")) + "Tool"
    params = list(ir.parameters.keys())
    arg_sig = ", ".join(
        ["self"] + [f"{p}=None" for p in params] + ["dry_run=True", "allow_network=None"]
    )
    body = render_executable_steps(ir, indent="        ")
    requires_net = "True" if ir.requires_network else "False"
    src = (
        f'"""Auto-generated CrewAI tool for {ir.name} (guarded execution)."""\n'
        f"\n"
        f"from crewai.tools import BaseTool\n"
        f"\n"
        f"{EXEC_PREAMBLE}\n"
        f"\n"
        f"class {cls_name}(BaseTool):\n"
        f"    name: str = {ir.name!r}\n"
        f"    description: str = {ir.description!r}\n"
        f"\n"
        f"    def _run({arg_sig}):\n"
        f"        results = []\n"
        f"        if allow_network is None:\n"
        f"            allow_network = {requires_net}\n"
        f"{body}\n"
        f"        return results\n"
    )
    return CompiledArtefact(
        framework=FRAMEWORK,
        filename=safe_filename(ir, ".py"),
        content=src,
        metadata={"class": cls_name},
    )


def validate(artefact: CompiledArtefact) -> bool:
    """Parse, find a *Tool class with a real _run body, and instantiate it when
    crewai is installed."""
    try:
        tree = ast.parse(artefact.content)
    except SyntaxError:
        return False
    classes = [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]
    tool_classes = [c for c in classes if "Tool" in c.name]
    if not tool_classes:
        return False
    # Non-triviality: _run must do work, not just `return <literal>`.
    if "_run_cmd(" not in artefact.content and "results.append(" not in artefact.content:
        return False
    try:
        import crewai  # type: ignore[import-not-found]  # noqa: F401
    except ImportError:
        return True
    ns: dict = {}
    try:
        import builtins

        from crewai.tools import BaseTool  # type: ignore[import-not-found]

        exec(builtins.compile(artefact.content, "<generated-crewai>", "exec"), ns)  # noqa: S102
        # Pick the generated subclass, not the imported BaseTool itself.
        cls = next(
            v for v in ns.values()
            if isinstance(v, type) and issubclass(v, BaseTool) and v is not BaseTool
        )
        cls()  # instantiate
    except Exception:
        return False
    return True
