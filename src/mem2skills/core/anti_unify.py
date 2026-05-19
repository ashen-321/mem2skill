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


def anti_unify(bundles: List[EpisodeBundle]) -> Optional[AbstractedTrace]:
    """Produce the most-specific generalisation over a cluster of bundles.

    Returns None if the cluster has fewer than 2 episodes or no common skeleton.
    """
    if len(bundles) < 2:
        return None

    seqs = [_tool_name_seq(b) for b in bundles]
    skeleton = _common_skeleton(seqs)
    if not skeleton:
        return None

    # Use the first bundle as the alignment template; for each surviving call,
    # gather corresponding arg-value sets across all bundles to detect parameters.
    template = bundles[0].tool_calls
    other_calls: List[List[ToolCallRecord]] = []
    for b in bundles[1:]:
        # Re-align b to bundles[0] via LCS; index map base→b
        pairs = dict(_lcs_indices(seqs[0], _tool_name_seq(b)))
        other_calls.append([b.tool_calls[pairs[i]] for i in skeleton if i in pairs])
    # ensure all aligned lists have len(skeleton)
    aligned_template = [template[i] for i in skeleton]
    other_calls = [oc for oc in other_calls if len(oc) == len(skeleton)]
    if not other_calls:
        return None

    steps: List[AbstractStep] = []
    parameters: Dict[str, List[Any]] = {}
    pcount = 0

    for k, base in enumerate(aligned_template):
        per_call_args: List[Dict[str, Any]] = [base.args] + [oc[k].args for oc in other_calls]
        consts: Dict[str, Any] = {}
        params: Dict[str, str] = {}
        all_keys = set()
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
        steps.append(AbstractStep(tool=base.tool, args=consts, params=params))

    coverage = (len(other_calls) + 1) / len(bundles)
    return AbstractedTrace(steps=steps, parameters=parameters, coverage=coverage)
