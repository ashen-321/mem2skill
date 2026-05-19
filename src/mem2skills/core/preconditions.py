"""Synthesize pre/post-conditions from a cluster of EpisodeBundles.

Conditions are expressed as short, human-readable predicates that compilers
may translate into framework-native guards. The current implementation
extracts heuristic facts from common tool-call patterns rather than performing
state inference.
"""

from __future__ import annotations

from typing import List, Tuple

from mem2skills.core.episode import EpisodeBundle, is_success


def synthesize_pre_post(bundles: List[EpisodeBundle]) -> Tuple[List[str], List[str]]:
    """Return (preconditions, postconditions)."""
    pre: List[str] = []
    post: List[str] = []

    tools_seen = set()
    for b in bundles:
        for tc in b.tool_calls:
            tools_seen.add(tc.tool)

    if "Bash" in tools_seen:
        pre.append("environment.shell_available")
    if "Read" in tools_seen or "Edit" in tools_seen or "Write" in tools_seen:
        pre.append("filesystem.writable")

    successful = sum(1 for b in bundles if is_success(b))
    if successful >= max(1, len(bundles) // 2):
        post.append("outcome.observable_success")

    # If every cluster member ended with exit_zero or tests_passed,
    # we can promise a stronger postcondition.
    if bundles and all(b.success_signal in ("tests_passed", "exit_zero") for b in bundles):
        post.append("exit_code.zero")

    return pre, post
