"""Program-form induction.

When the abstracted trace is fully deterministic — every step has a fixed tool
sequence and either constant args or simply substituted parameters — we can
emit a single `program:` block instead of a `steps:` list. This corresponds to
Memp's "Proceduralization" form (DESIGN.md §3.4).

The current implementation handles the common case of pure-Bash or pure-Edit
sequences. For everything else we return None and the caller falls back to
`steps:`.
"""

from __future__ import annotations

from typing import Optional

from mem2skills.core.anti_unify import AbstractedTrace


_DETERMINISTIC_TOOLS = {"Bash"}


def maybe_induce_program(trace: AbstractedTrace) -> Optional[str]:
    """Return a program string, or None if `steps:` is preferable."""
    if not trace.steps:
        return None
    if not all(s.tool in _DETERMINISTIC_TOOLS for s in trace.steps):
        return None

    lines = []
    has_constant = False
    for step in trace.steps:
        # Bash steps: render `command` either as constant or as ${param}
        cmd_const = step.args.get("command")
        cmd_param = step.params.get("command")
        if cmd_const is not None:
            lines.append(str(cmd_const))
            has_constant = True
        elif cmd_param is not None:
            lines.append("${" + cmd_param + "}")
        else:
            return None  # bash step without a command — cannot proceduralise
    # Refuse to emit a degenerate program made entirely of parameter
    # substitutions (e.g. just `${p0_command}`): it carries no captured
    # content. Fall back to `steps:` so the tool + param mapping at
    # least remains visible, and the per-episode `examples` metadata
    # surfaces the concrete commands.
    if not has_constant:
        return None
    return "\n".join(lines)
