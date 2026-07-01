"""Bridge to the real mem2skills RLVR sandbox verifier.

The demo's "Live Verify" panel calls the *actual* pipeline code
(``mem2skills.core.verifier_rlvr.verify_rlvr``), not a re-implementation. A skill
is wrapped in a ``SkillIR`` with a ``program`` procedure, then scored by genuine
sandboxed command execution (``core/rollout_sandbox``): each command runs in an
ephemeral temp dir with a hard timeout and no network; reward is 1.0 iff every
command exits 0, else 0.0. Destructive commands are refused before execution.

To keep an open web endpoint safe we only ever verify:
  * a curated set of read-only **presets**, or
  * a skill already present in the local DB whose stored command is non-destructive.

Free-form command input is intentionally *not* accepted.
"""

from __future__ import annotations

from typing import Optional

# Curated, read-only presets that demonstrate pass vs. fail without side effects.
PRESETS = [
    {"id": "ls", "label": "List files (ls)", "command": "ls",
     "note": "Exits 0, so the sandbox reward is 1.0 — but note: upstream, the "
             "triviality gate would never let `ls` become a skill in the first "
             "place. Passing RLVR ≠ being worth keeping."},
    {"id": "echo", "label": "Print a string (echo)", "command": "echo mem2skills",
     "note": "Succeeds in the sandbox; reward 1.0."},
    {"id": "python-version", "label": "Check Python (python3 --version)",
     "command": "python3 --version", "note": "Probes the toolchain; exits 0."},
    {"id": "true-false", "label": "Failing command (false)", "command": "false",
     "note": "Exits non-zero — reward 0.0, fails the RLVR gate."},
    {"id": "missing", "label": "Nonexistent binary", "command": "this_binary_does_not_exist_xyz",
     "note": "Command not found → non-zero exit → reward 0.0."},
    {"id": "destructive", "label": "Destructive (rm -rf) — refused", "command": "rm -rf /tmp/x",
     "note": "The sandbox refuses destructive commands; falls back to heuristic scoring."},
]

_PRESET_BY_ID = {p["id"]: p for p in PRESETS}


def _build_ir(name: str, command: str, coverage: float = 0.6):
    from mem2skills.core.skill_ir import Procedure, Provenance, SkillIR

    ir = SkillIR(
        name=name,
        description=f"Demo skill running: {command}"[:1024],
        procedure=Procedure(program=command),
        provenance=Provenance(
            source_episodes=["ep-demo"],
            induction_method="legacy-import",
            confidence=0.7,
        ),
        metadata={"coverage": coverage, "intent_cluster": "demo"},
    )
    ir.validate()
    return ir


def verify_preset(preset_id: str) -> dict:
    preset = _PRESET_BY_ID.get(preset_id)
    if preset is None:
        return {"ok": False, "error": f"unknown preset {preset_id!r}"}
    return _run(name=f"demo-{preset_id}", command=preset["command"], note=preset.get("note"))


def verify_skill_command(skill_name: str, command: str) -> dict:
    """Verify a command sourced from a real DB skill (still guarded by the sandbox)."""
    safe_name = "".join(c if c.isalnum() or c == "-" else "-" for c in skill_name.lower())[:64] or "skill"
    return _run(name=f"sk-{safe_name}", command=command, note="Command sourced from a stored skill.")


def _run(name: str, command: str, note: Optional[str] = None) -> dict:
    """Invoke the real verifier and report exactly what ran and how it scored."""
    try:
        from mem2skills.core.rollout_sandbox import run_rollout
        from mem2skills.core.verifier_rlvr import passes, verify_rlvr
    except Exception as exc:  # pragma: no cover - import guard for partial installs
        return {"ok": False, "error": f"mem2skills not importable: {exc}"}

    try:
        ir = _build_ir(name, command)
        # First, the raw sandbox reward (None ⇒ not shell-executable / refused).
        raw_reward = run_rollout(ir)
        # Then the full RLVR pass: populates pass_rate + generalization_gap and
        # records whether scoring was 'sandbox' (real exec) or 'heuristic'.
        verify_rlvr(ir)
        v = ir.verification
        method = ir.metadata.get("rlvr_method", "heuristic")
        return {
            "ok": True,
            "command": command,
            "note": note,
            "raw_reward": raw_reward,
            "method": method,
            "sandbox_executed": method == "sandbox",
            "rlvr_pass_rate": v.rlvr_pass_rate,
            "generalization_gap": v.generalization_gap,
            "passes_gate": passes(ir),
            "explanation": _explain(method, raw_reward, passes(ir)),
        }
    except Exception as exc:  # pragma: no cover - defensive
        return {"ok": False, "command": command, "error": str(exc)}


def _explain(method: str, raw_reward, passed: bool) -> str:
    if method == "sandbox":
        if raw_reward == 1.0:
            return ("Every command ran in an isolated sandbox and exited 0 → reward 1.0. "
                    "Pass-rate clears the 0.70 RLVR threshold, so this IR would advance "
                    "candidate → rlvr_passed.")
        return ("A command exited non-zero (or timed out) in the sandbox → reward 0.0. "
                "Pass-rate is below the 0.70 threshold, so this IR stays a candidate.")
    return ("Not shell-executable here (placeholder/destructive command), so the sandbox "
            "deferred to the deterministic heuristic scorer. Method is reported honestly as "
            "'heuristic' — never conflated with a real sandbox pass.")
