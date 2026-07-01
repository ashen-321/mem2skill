"""Stage 2 (Abstract): EpisodeBundles → candidate Skill IRs.

Given a cluster of episodes that share an intent, run anti-unification and emit
a SkillIR with status='candidate' and confidence=0. The induction method is
recorded as 'anti-unification'; if a deterministic program form is preferable
(detected by program_induction.py), we emit `program:` instead of `steps:`.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from mem2skills.core.anti_unify import AbstractedTrace, anti_unify
from mem2skills.core.episode import EpisodeBundle
from mem2skills.core.preconditions import synthesize_pre_post
from mem2skills.core.program_induction import maybe_induce_program
from mem2skills.core.skill_ir import (
    ParamSpec,
    Procedure,
    Provenance,
    SkillIR,
    canonical_name,
)
from mem2skills.core.skill_value import cluster_skill_value, is_high_value_cluster


def cluster_label(bundles: list[EpisodeBundle]) -> str:
    """Short, kebab-case identifier inferred from the cluster's most common tokens."""
    tokens: Counter = Counter()
    for b in bundles:
        for tok in (b.task_intent or "").lower().split():
            tok = "".join(c for c in tok if c.isalnum())
            if len(tok) >= 4:
                tokens[tok] += 1
    top = [t for t, _ in tokens.most_common(3)]
    return canonical_name("-".join(top) or "candidate-skill")


def _description(bundles: list[EpisodeBundle], n_chars: int = 240) -> str:
    intents = [b.task_intent for b in bundles if b.task_intent]
    base = intents[0] if intents else "Induced skill from session episodes."
    return base[:n_chars]


def abstract_cluster(
    bundles: list[EpisodeBundle],
    *,
    cluster_id: str | None = None,
    prefer_program_form: bool = True,
    min_cluster_value: float = 0.55,
) -> SkillIR | None:
    """Anti-unify a cluster and emit a candidate SkillIR.

    Returns None when the cluster has insufficient structure to abstract.
    """
    if not is_high_value_cluster(bundles, min_value=min_cluster_value):
        return None

    trace = anti_unify(bundles)
    if trace is None:
        return None

    name = cluster_label(bundles)
    desc = _description(bundles)
    parameters = _build_param_specs(trace)
    pre, post = synthesize_pre_post(bundles)

    # Decide between program: and steps:
    procedure: Procedure
    program: str | None = None
    if prefer_program_form:
        program = maybe_induce_program(trace)
    if program is not None:
        procedure = Procedure(program=program)
    else:
        procedure = Procedure(steps=_steps_from_trace(trace))

    metadata: dict[str, Any] = {
        "intent_cluster": cluster_id or name,
        "cluster_size": len(bundles),
        "coverage": trace.coverage,
        "skill_value": round(cluster_skill_value(bundles), 4),
    }
    # Concrete content harvested from the source episodes — promoted to
    # first-class IR fields so ``m2s skill show`` and downstream consumers
    # see real commands / file paths / tool sequences, not just the
    # abstract prompt with ``${pN_*}`` placeholders.
    examples = _examples_from_trace(trace)
    resources = _resources_from_bundles(bundles)
    observed_traces = _tool_inventory_from_bundles(bundles)

    induction_method = "trace2skill" if len(bundles) == 1 else "anti-unification"

    ir = SkillIR(
        name=name,
        description=desc,
        procedure=procedure,
        provenance=Provenance(
            source_episodes=[b.episode_id for b in bundles],
            induction_method=induction_method,
            confidence=0.0,
        ),
        parameters=parameters,
        preconditions=pre,
        postconditions=post,
        metadata=metadata,
        examples=examples,
        resources=resources,
        observed_traces=observed_traces,
    )
    ir.validate()
    return ir


def abstract_memory_pattern(
    *,
    pattern_id: str,
    description: str,
    memory_entry_ids: list[str] | None = None,
    score: float = 0.0,
    frequency: int = 1,
) -> SkillIR:
    """Convert a recurring MEMORY.md pattern into a candidate Skill IR.

    Memory-derived skills are instruction/procedure artefacts rather than
    executable trace replays. They still carry provenance, confidence, and a
    manual procedure step so the same verification/curation/compilation path
    can handle them.
    """
    desc = _memory_description(description)
    tokens = [
        tok
        for tok in re.findall(r"[a-z0-9]+", desc.lower())
        if len(tok) >= 4 and tok not in {"when", "then", "this", "that", "with"}
    ]
    name_seed = "-".join(tokens[:5]) or f"memory-{pattern_id[:8]}"
    name = canonical_name(name_seed)
    entries = memory_entry_ids or [f"mem-{pattern_id}"]

    ir = SkillIR(
        name=name,
        description=desc[:1024],
        procedure=Procedure(
            steps=[
                {
                    "tool": "Memory",
                    "args": {"guidance": desc},
                    "output_excerpt_sample": desc[:200],
                }
            ]
        ),
        provenance=Provenance(
            source_episodes=[str(e) for e in entries],
            induction_method="trace2skill",
            confidence=round(min(1.0, max(0.0, score)), 4),
        ),
        preconditions=["memory.pattern_recurred"],
        postconditions=["agent.applies_memory_guidance"],
        metadata={
            "intent_cluster": name,
            "cluster_size": max(1, frequency),
            "coverage": 0.9,
            "skill_value": round(min(1.0, max(0.0, score)), 4),
            "source_type": "memory",
            "memory_entry_ids": entries,
        },
        observed_traces=[["Memory"]],
    )
    ir.validate()
    return ir


def _memory_description(text: str) -> str:
    """Collapse markdown memory text into one concise routing description."""
    stripped = re.sub(r"^#+\s*", "", text.strip())
    stripped = re.sub(r"\s+", " ", stripped)
    return stripped or "Apply recurring project memory guidance."


def _build_param_specs(trace: AbstractedTrace) -> dict[str, ParamSpec]:
    """Infer ParamSpec per parameter from the observed value sets."""
    specs: dict[str, ParamSpec] = {}
    for pname, values in trace.parameters.items():
        non_null = [v for v in values if v is not None]
        if not non_null:
            specs[pname] = ParamSpec(type="string", required=False)
            continue
        sample = non_null[0]
        if isinstance(sample, bool):
            t = "boolean"
        elif isinstance(sample, int):
            t = "integer"
        elif isinstance(sample, float):
            t = "number"
        elif isinstance(sample, str) and ("/" in sample or sample.startswith(".")):
            t = "path"
        else:
            t = "string"
        specs[pname] = ParamSpec(type=t, required=True)
    return specs


def _steps_from_trace(trace: AbstractedTrace) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    for s in trace.steps:
        step: dict[str, Any] = {"tool": s.tool}
        if s.args:
            step["args"] = dict(s.args)
        if s.params:
            step["params"] = dict(s.params)
        if s.optional:
            step["optional"] = True
        if s.examples:
            step["examples"] = {k: list(v) for k, v in s.examples.items()}
        if s.exit_codes:
            step["exit_codes"] = list(s.exit_codes)
        if s.error_excerpts:
            step["error_excerpts"] = list(s.error_excerpts)
        if s.output_excerpt_sample:
            step["output_excerpt_sample"] = s.output_excerpt_sample
        steps.append(step)
    return steps


# Tools whose primary argument is a filesystem path — used to harvest
# resource references so the compiled SKILL.md cites concrete files.
_PATH_TOOLS = {
    "Read": ("file_path",),
    "Edit": ("file_path",),
    "Write": ("file_path",),
    "NotebookEdit": ("notebook_path",),
    "Glob": ("pattern", "path"),
    "Grep": ("path",),
}


def _short(value: Any, n: int = 200) -> str:
    s = str(value).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def _examples_from_trace(
    trace: AbstractedTrace, *, max_per_param: int = 3
) -> dict[str, list[str]]:
    """Up to `max_per_param` concrete sample values per parameter.

    Surfaces the actual command strings / paths / etc. that the abstraction
    hid behind ``${p0_command}``-style placeholders.
    """
    out: dict[str, list[str]] = {}
    for pname, values in trace.parameters.items():
        seen: list[str] = []
        for v in values:
            if v is None:
                continue
            s = _short(v)
            if s and s not in seen:
                seen.append(s)
            if len(seen) >= max_per_param:
                break
        if seen:
            out[pname] = seen
    return out


def _resources_from_bundles(
    bundles: list[EpisodeBundle], *, max_paths: int = 12
) -> list[str]:
    """Distinct file paths referenced by the cluster's path-aware tools."""
    seen: list[str] = []
    for b in bundles:
        for tc in b.tool_calls:
            keys = _PATH_TOOLS.get(tc.tool)
            if not keys:
                continue
            for k in keys:
                v = tc.args.get(k)
                if not v or not isinstance(v, str):
                    continue
                s = _short(v)
                if s not in seen:
                    seen.append(s)
                if len(seen) >= max_paths:
                    return seen
    return seen


def _tool_inventory_from_bundles(
    bundles: list[EpisodeBundle], *, max_episodes: int = 3
) -> list[list[str]]:
    """Per-episode tool sequences (broader process view).

    The anti-unified ``steps`` keep only what survives across the whole
    cluster, so unique tools per episode (e.g. an Agent kick-off, a
    WebFetch lookup) get dropped. Recording the raw sequences lets the
    compiled SKILL.md show the broader workflow each example actually used.
    """
    out: list[list[str]] = []
    for b in bundles[:max_episodes]:
        seq = [tc.tool for tc in b.tool_calls if tc.tool]
        if seq:
            out.append(seq)
    return out
