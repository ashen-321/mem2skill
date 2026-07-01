"""Program-form induction.

When the abstracted trace is dominated by deterministic shell steps, we can emit
a single `program:` block (an ordered list of shell commands) instead of a
`steps:` list. This corresponds to Memp's "Proceduralization" form (DESIGN.md
§3.4) and is what lets the compilers emit a runnable script rather than prose.

Strategy: a trace qualifies as a program when its *required* (non-optional) steps
are all `Bash`, and every such step yields a concrete command — either a constant
arg, a `${param}` substitution, or a captured example command. Optional steps
(episode-unique tails) are ignored for the program skeleton. Anything else
returns None and the caller falls back to `steps:`.
"""

from __future__ import annotations

from typing import Optional

from mem2skills.core.anti_unify import AbstractedTrace, AbstractStep

_SHELL_TOOLS = {"Bash"}


def _command_for_step(step: AbstractStep) -> Optional[str]:
    """Best command for a Bash step, or None if none is recoverable.

    Preference: constant arg > ``${param}`` placeholder > captured example.
    Constant/param come first so the program stays a faithful anti-unification
    template (a varying command becomes ``${param}``, resolved at run time). The
    example fallback only fires when a step carries neither — it keeps otherwise
    unrenderable steps from aborting the whole program.
    """
    cmd_const = step.args.get("command")
    if cmd_const is not None:
        return str(cmd_const)

    cmd_param = step.params.get("command")
    if cmd_param is not None:
        return "${" + cmd_param + "}"

    examples = step.examples.get("command") if step.examples else None
    if examples:
        return str(examples[0])

    return None


def maybe_induce_program(trace: AbstractedTrace) -> Optional[str]:
    """Return a newline-joined shell program, or None if `steps:` is preferable.

    Emits a program only when *every* step (required and optional) is a shell
    step — so traces carrying non-Bash steps (Read/Edit/WebFetch/Agent) keep
    the richer `steps:` form, which the compilers now render as executable too.
    """
    if not trace.steps:
        return None
    if not all(s.tool in _SHELL_TOOLS for s in trace.steps):
        return None

    lines = []
    has_constant = False
    for step in trace.steps:
        cmd = _command_for_step(step)
        if cmd is None:
            return None  # a bash step with no recoverable command
        lines.append(cmd)
        # Track whether we have at least one concrete (non-placeholder) command.
        if not (cmd.startswith("${") and cmd.endswith("}")):
            has_constant = True

    # Refuse a degenerate program made entirely of bare ${param} placeholders:
    # it carries no captured content. Fall back to `steps:` so the tool + param
    # mapping and per-step examples remain visible.
    if not has_constant:
        return None

    return "\n".join(lines)
