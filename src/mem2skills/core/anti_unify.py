"""Anti-unification over tool-call sequences.

Given several EpisodeBundles judged to share an intent, derive the most-specific
generalisation: tool-by-tool aligned, with concrete arg values that vary across
episodes replaced by parameter placeholders.

This is a *deterministic, offline* approximation of higher-order anti-unification
sufficient for skill induction (DESIGN.md §3.4). For sequences of unequal length,
we use the longest common subsequence of tool names as the alignment skeleton.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional, Sequence, Tuple

from mem2skills.core.episode import EpisodeBundle, ToolCallRecord


@dataclass
class AbstractStep:
    tool: str
    args: Dict[str, Any] = field(default_factory=dict)   # constants
    params: Dict[str, str] = field(default_factory=dict)  # arg_name -> param name
    # Set True for steps that appeared in *some* but not all source episodes
    # (episode-unique tools recovered from the union of tool sequences).
    optional: bool = False
    # Per-step concrete content harvested from the source ToolCallRecords
    # — surfaces the actual command strings, paths, exit codes, and error
    # text that anti-unification would otherwise hide behind ${pN_*}.
    examples: Dict[str, List[Any]] = field(default_factory=dict)
    exit_codes: List[int] = field(default_factory=list)
    error_excerpts: List[str] = field(default_factory=list)
    output_excerpt_sample: Optional[str] = None


@dataclass
class AbstractedTrace:
    steps: List[AbstractStep]
    parameters: Dict[str, List[Any]]   # param_name -> observed values across episodes
    coverage: float                    # fraction of input episodes whose calls aligned


def _tool_name_seq(b: EpisodeBundle) -> List[str]:
    return [tc.tool for tc in b.tool_calls]


def _lcs_indices(a: Sequence[str], b: Sequence[str]) -> List[Tuple[int, int]]:
    """Index pairs forming the LCS between two tool-name sequences."""
    sm = SequenceMatcher(a=list(a), b=list(b), autojunk=False)
    pairs: List[Tuple[int, int]] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                pairs.append((i1 + k, j1 + k))
    return pairs


def _common_skeleton(seqs: List[List[str]]) -> List[int]:
    """Return tool-call indices into seqs[0] that survive in all other seqs."""
    if not seqs:
        return []
    base = seqs[0]
    surviving = list(range(len(base)))
    for other in seqs[1:]:
        pairs = _lcs_indices(base, other)
        kept = {i for (i, _) in pairs}
        surviving = [i for i in surviving if i in kept]
    return surviving


_MAX_PER_STEP_EXAMPLES = 3
_MAX_PER_STEP_ERRORS = 3
_MAX_PER_STEP_EXITS = 5


def _dedup(values: List[Any], cap: int) -> List[Any]:
    seen: List[Any] = []
    for v in values:
        if v is None:
            continue
        # repr-based dedup keeps unhashable types working
        if all(repr(v) != repr(s) for s in seen):
            seen.append(v)
        if len(seen) >= cap:
            break
    return seen


def anti_unify(bundles: List[EpisodeBundle]) -> Optional[AbstractedTrace]:
    """Produce the most-specific generalisation over a cluster of bundles.

    Returns None when the cluster has no common skeleton. Single-episode
    clusters are handled by :func:`trace2skill` instead.
    """
    if len(bundles) == 1:
        return trace2skill(bundles[0])
    if len(bundles) < 2:
        return None

    seqs = [_tool_name_seq(b) for b in bundles]
    skeleton = _common_skeleton(seqs)
    if not skeleton:
        return None

    # Use the first bundle as the alignment template; for each surviving call,
    # gather corresponding arg-value sets across all bundles to detect parameters.
    template = bundles[0].tool_calls
    # Per-bundle map: base_idx -> bundle's tool_calls index (None for bundle 0).
    aligned_records: List[List[ToolCallRecord]] = [[template[i] for i in skeleton]]
    kept_indices_per_bundle: List[set] = [set(skeleton)]
    for b in bundles[1:]:
        pairs = dict(_lcs_indices(seqs[0], _tool_name_seq(b)))
        if any(i not in pairs for i in skeleton):
            # this bundle didn't align fully; skip its skeleton contribution
            continue
        aligned_records.append([b.tool_calls[pairs[i]] for i in skeleton])
        kept_indices_per_bundle.append({pairs[i] for i in skeleton})
    if len(aligned_records) < 2:
        return None

    steps: List[AbstractStep] = []
    parameters: Dict[str, List[Any]] = {}
    pcount = 0

    for k in range(len(skeleton)):
        per_call_records = [recs[k] for recs in aligned_records]
        per_call_args: List[Dict[str, Any]] = [r.args for r in per_call_records]
        consts: Dict[str, Any] = {}
        params: Dict[str, str] = {}
        all_keys: set = set()
        for d in per_call_args:
            all_keys.update(d.keys())
        for key in sorted(all_keys):
            values = [d.get(key) for d in per_call_args]
            uniq = {repr(v) for v in values}
            if len(uniq) == 1 and values[0] is not None:
                consts[key] = values[0]
            else:
                pname = f"p{pcount}_{key}"
                pcount += 1
                params[key] = pname
                parameters[pname] = values

        # Per-step concrete content (examples per parameterised arg, plus
        # exit / error / output samples).
        step_examples: Dict[str, List[Any]] = {}
        for arg_key in params:
            samples = _dedup(
                [d.get(arg_key) for d in per_call_args], _MAX_PER_STEP_EXAMPLES
            )
            if samples:
                step_examples[arg_key] = samples
        exit_codes = [r.exit_code for r in per_call_records if r.exit_code is not None]
        errors = [r.error for r in per_call_records if r.error]
        out_excerpt = next(
            (r.output_excerpt for r in per_call_records if r.output_excerpt), None
        )
        steps.append(
            AbstractStep(
                tool=per_call_records[0].tool,
                args=consts,
                params=params,
                optional=False,
                examples=step_examples,
                exit_codes=exit_codes[:_MAX_PER_STEP_EXITS],
                error_excerpts=[e[:200] for e in errors[:_MAX_PER_STEP_ERRORS]],
                output_excerpt_sample=out_excerpt,
            )
        )

    # --- union semantics: append episode-unique tools as optional steps ----
    optional_by_tool: Dict[str, List[ToolCallRecord]] = {}
    # Bundle 0
    for k, tc in enumerate(bundles[0].tool_calls):
        if k not in kept_indices_per_bundle[0]:
            optional_by_tool.setdefault(tc.tool, []).append(tc)
    # Bundles 1..n  (use freshly-recomputed pairs to find each bundle's kept set)
    for j, b in enumerate(bundles[1:], start=1):
        pairs = dict(_lcs_indices(seqs[0], _tool_name_seq(b)))
        kept = {pairs[i] for i in skeleton if i in pairs}
        for k, tc in enumerate(b.tool_calls):
            if k not in kept:
                optional_by_tool.setdefault(tc.tool, []).append(tc)

    for tool, calls in optional_by_tool.items():
        arg_examples: Dict[str, List[Any]] = {}
        for tc in calls:
            for k, v in tc.args.items():
                arg_examples.setdefault(k, []).append(v)
        steps.append(
            AbstractStep(
                tool=tool,
                args={},
                params={},
                optional=True,
                examples={
                    k: _dedup(v, _MAX_PER_STEP_EXAMPLES)
                    for k, v in arg_examples.items()
                },
                exit_codes=[
                    tc.exit_code for tc in calls if tc.exit_code is not None
                ][:_MAX_PER_STEP_EXITS],
                error_excerpts=[
                    (tc.error or "")[:200] for tc in calls if tc.error
                ][:_MAX_PER_STEP_ERRORS],
                output_excerpt_sample=next(
                    (tc.output_excerpt for tc in calls if tc.output_excerpt), None
                ),
            )
        )

    coverage = len(aligned_records) / len(bundles)
    return AbstractedTrace(steps=steps, parameters=parameters, coverage=coverage)


def trace2skill(bundle: EpisodeBundle) -> Optional[AbstractedTrace]:
    """Single-episode rich trace: emit one verbatim AbstractStep per call.

    No parameters are extracted (there is nothing to anti-unify against), so
    each step carries literal args and the original exit / error / output
    context. The caller records ``induction_method='trace2skill'``.
    """
    if not bundle.tool_calls:
        return None
    steps: List[AbstractStep] = []
    for tc in bundle.tool_calls:
        steps.append(
            AbstractStep(
                tool=tc.tool,
                args=dict(tc.args),
                params={},
                optional=False,
                examples={},
                exit_codes=[tc.exit_code] if tc.exit_code is not None else [],
                error_excerpts=[tc.error[:200]] if tc.error else [],
                output_excerpt_sample=tc.output_excerpt,
            )
        )
    return AbstractedTrace(steps=steps, parameters={}, coverage=1.0)
