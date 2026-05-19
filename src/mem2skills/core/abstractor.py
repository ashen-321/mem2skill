"""Stage 2 (Abstract): EpisodeBundles → candidate Skill IRs.

Given a cluster of episodes that share an intent, run anti-unification and emit
a SkillIR with status='candidate' and confidence=0. The induction method is
recorded as 'anti-unification'; if a deterministic program form is preferable
(detected by program_induction.py), we emit `program:` instead of `steps:`.
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Dict, List, Optional

from mem2skills.core.anti_unify import AbstractedTrace, anti_unify
from mem2skills.core.episode import EpisodeBundle
from mem2skills.core.program_induction import maybe_induce_program
from mem2skills.core.preconditions import synthesize_pre_post
from mem2skills.core.skill_ir import (
    ParamSpec,
    Procedure,
    Provenance,
    SkillIR,
    canonical_name,
)


def cluster_label(bundles: List[EpisodeBundle]) -> str:
    """Short, kebab-case identifier inferred from the cluster's most common tokens."""
    tokens: Counter = Counter()
    for b in bundles:
        for tok in (b.task_intent or "").lower().split():
            tok = "".join(c for c in tok if c.isalnum())
            if len(tok) >= 4:
                tokens[tok] += 1
    top = [t for t, _ in tokens.most_common(3)]
    return canonical_name("-".join(top) or "candidate-skill")


def _description(bundles: List[EpisodeBundle], n_chars: int = 240) -> str:
    intents = [b.task_intent for b in bundles if b.task_intent]
    base = intents[0] if intents else "Induced skill from session episodes."
    return base[:n_chars]


def abstract_cluster(
    bundles: List[EpisodeBundle],
    *,
    cluster_id: Optional[str] = None,
    prefer_program_form: bool = True,
) -> Optional[SkillIR]:
    """Anti-unify a cluster and emit a candidate SkillIR.

    Returns None when the cluster has insufficient structure to abstract.
    """
    trace = anti_unify(bundles)
    if trace is None:
        return None

    name = cluster_label(bundles)
    desc = _description(bundles)
    parameters = _build_param_specs(trace)
    pre, post = synthesize_pre_post(bundles)

    # Decide between program: and steps:
    procedure: Procedure
    program: Optional[str] = None
    if prefer_program_form:
        program = maybe_induce_program(trace)
    if program is not None:
        procedure = Procedure(program=program)
    else:
        procedure = Procedure(steps=_steps_from_trace(trace))

    metadata: Dict[str, Any] = {
        "intent_cluster": cluster_id or name,
        "cluster_size": len(bundles),
        "coverage": trace.coverage,
    }

    ir = SkillIR(
        name=name,
        description=desc,
        procedure=procedure,
        provenance=Provenance(
            source_episodes=[b.episode_id for b in bundles],
            induction_method="anti-unification",
            confidence=0.0,
        ),
        parameters=parameters,
        preconditions=pre,
        postconditions=post,
        metadata=metadata,
    )
    ir.validate()
    return ir


def _build_param_specs(trace: AbstractedTrace) -> Dict[str, ParamSpec]:
    """Infer ParamSpec per parameter from the observed value sets."""
    specs: Dict[str, ParamSpec] = {}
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


def _steps_from_trace(trace: AbstractedTrace) -> List[Dict[str, Any]]:
    steps: List[Dict[str, Any]] = []
    for s in trace.steps:
        step: Dict[str, Any] = {"tool": s.tool}
        if s.args:
            step["args"] = dict(s.args)
        if s.params:
            step["params"] = dict(s.params)
        steps.append(step)
    return steps
