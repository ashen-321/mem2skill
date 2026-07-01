"""Stage 3 — real RLVR sandbox rollout scorer.

Replaces the coverage+noise placeholder with genuine command execution for
program-form (and Bash-step) skills: each rollout runs the skill's commands in
an ephemeral temp dir with a hard timeout and (by default) no network, then
derives reward from real exit codes. Pure-stdlib, offline, no new deps —
consistent with the project's air-gapped guarantee (DESIGN.md §9.4).

Skills that aren't shell-executable (mixed-tool steps with no recoverable
command) return `None`, signalling the caller to fall back to the heuristic
scorer. This keeps the distinction honest: `m2s status` can report which skills
were sandbox-scored vs heuristic-scored.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass

from mem2skills.adapters._common import _is_destructive
from mem2skills.core.skill_ir import SkillIR


@dataclass
class SandboxConfig:
    timeout_sec: int = 60
    allow_network: bool = False


def _commands_for_ir(ir: SkillIR) -> list[str] | None:
    """Extract a concrete, executable command list from an IR, or None.

    program-form → its lines. steps-form → the concrete `command` of each Bash
    step (constant arg or first captured example). Returns None when the skill
    has no recoverable shell commands (defer to the heuristic scorer) or when
    any command is destructive (never auto-executed).
    """
    cmds: list[str] = []
    if ir.procedure.program:
        cmds = [ln.strip() for ln in ir.procedure.program.splitlines() if ln.strip()]
    else:
        for step in ir.procedure.steps or []:
            if not isinstance(step, dict) or step.get("tool") != "Bash":
                continue
            args = step.get("args") or {}
            examples = (step.get("examples") or {}).get("command")
            cmd = args.get("command")
            if cmd is None and isinstance(examples, list) and examples:
                cmd = examples[0]
            if cmd:
                cmds.append(str(cmd))

    if not cmds:
        return None
    # Skip ${param} placeholders — not concretely runnable in an unbound rollout.
    cmds = [c for c in cmds if "${" not in c]
    if not cmds:
        return None
    if any(_is_destructive(c) for c in cmds):
        return None
    return cmds


def trace_replay_score(ir: SkillIR) -> float | None:
    """Score a steps-form skill from observed per-step exit-code evidence.

    Recovery skills often start with an expected failing command, then finish
    with a successful verification command. Running the captured commands in an
    empty tempdir incorrectly rejects that class. When the IR has recorded
    `exit_codes`, use them as the verifier trace: at least one terminal success
    passes; all-failure evidence rejects; no evidence defers to the sandbox or
    heuristic.
    """
    if ir.procedure.program or not ir.procedure.steps:
        return None

    evidence: list[tuple[int, list[int]]] = []
    for idx, step in enumerate(ir.procedure.steps):
        if not isinstance(step, dict):
            continue
        raw_codes = step.get("exit_codes") or []
        codes = [int(c) for c in raw_codes if isinstance(c, int)]
        if codes:
            evidence.append((idx, codes))

    if not evidence:
        return None

    # The final evidence-bearing step is the postcondition proxy. If it never
    # succeeded, the skill did not demonstrate a successful recovery.
    _last_idx, last_codes = evidence[-1]
    if any(code == 0 for code in last_codes):
        return 1.0
    return 0.0


def run_rollout(
    ir: SkillIR, *, config: SandboxConfig | None = None
) -> float | None:
    """Execute the skill's commands in a sandbox; return reward in {0.0, 1.0}.

    Reward 1.0 iff every command exits 0 within the timeout. Returns None when
    the skill isn't shell-executable (caller should fall back to a heuristic).
    """
    cfg = config or SandboxConfig()
    cmds = _commands_for_ir(ir)
    if cmds is None:
        return None

    workdir = tempfile.mkdtemp(prefix="m2s-rollout-")
    env = dict(os.environ)
    if not (cfg.allow_network or ir.requires_network):
        # Best-effort offline: blank proxies + sentinel that honouring tools read.
        env.update({"http_proxy": "", "https_proxy": "", "no_proxy": "*",
                    "M2S_SANDBOX": "1"})
    try:
        for cmd in cmds:
            try:
                proc = subprocess.run(
                    cmd, shell=True, cwd=workdir, env=env,
                    capture_output=True, text=True, timeout=cfg.timeout_sec,
                )
            except subprocess.TimeoutExpired:
                return 0.0
            if proc.returncode != 0:
                return 0.0
        return 1.0
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def sandbox_score_fn(ir: SkillIR, variant_idx: int) -> float | None:
    """Adapter matching verifier_rlvr.ScoreFn: real reward, or None to defer.

    variant_idx is accepted for signature compatibility; the rollout is
    deterministic given the commands, so variants share the executed reward.
    """
    return run_rollout(ir)
