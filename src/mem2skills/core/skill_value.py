"""Signal filters for deciding whether an observed workflow merits a skill.

The pipeline should preserve expensive, transferable know-how and ignore
ambient shell/navigation activity. These helpers are shared by the legacy
pattern analyzer and the v0.4 Skill IR abstractor so both paths apply the same
low-value filters.
"""

from __future__ import annotations

import shlex
from collections.abc import Iterable
from typing import Any

from mem2skills.core.episode import EpisodeBundle

# Tools that are part of basic coding workflow. Sequences composed entirely of
# these need an additional high-value command/test/recovery signal before they
# should become skills.
BASIC_TOOLS = {
    "Read", "Edit", "Write", "Bash", "Glob", "Grep",
    "TaskUpdate", "TaskCreate", "TaskGet", "TaskList", "TaskOutput",
    "AskUserQuestion", "EnterPlanMode", "ExitPlanMode", "ToolSearch",
}

# Tools whose presence usually indicates transferable orchestration/research.
HIGH_SIGNAL_TOOLS = {
    "Agent",
    "WebFetch",
    "WebSearch",
    "NotebookEdit",
    "TodoWrite",
}

# Shell commands too trivial to ever become skills.
TRIVIAL_COMMANDS = {
    # File viewing/manipulation
    "cat", "head", "tail", "less", "more", "wc", "tee", "touch",
    # Directory navigation/listing
    "ls", "dir", "cd", "pwd", "tree",
    # File operations
    "cp", "mv", "rm", "mkdir", "rmdir", "ln", "chmod", "chown",
    # Search (the tool itself is trivial; specific patterns might not be)
    "find", "grep", "rg", "ag", "which", "where", "whereis", "locate",
    # Text processing basics
    "echo", "printf", "sort", "uniq", "cut", "tr", "sed", "awk",
    # System info
    "whoami", "hostname", "uname", "date", "env", "export", "set",
    # Process management
    "ps", "kill", "top", "htop", "sleep", "wait", "jobs", "fg", "bg",
    # Interpreters / REPLs (bare invocations)
    "python", "python3", "node", "ruby", "perl", "sh", "bash", "zsh",
    # Common but trivial
    "clear", "history", "man", "type", "file", "stat", "du", "df",
    "xargs", "true", "false", "test",
}

LOW_VALUE_SUBCOMMANDS = {
    ("git", "status"),
    ("git", "diff"),
    ("git", "log"),
    ("git", "show"),
    ("git", "branch"),
    ("npm", "list"),
    ("pip", "show"),
}

HIGH_VALUE_COMMANDS = {
    ("git", "bisect"),
    ("git", "rebase"),
    ("git", "cherry-pick"),
    ("git", "merge"),
    ("pytest",),
    ("ruff", "check"),
    ("mypy",),
    ("npm", "test"),
    ("npm", "run"),
    ("pnpm", "test"),
    ("pnpm", "run"),
    ("yarn", "test"),
    ("yarn", "run"),
    ("cargo", "test"),
    ("go", "test"),
    ("uv", "run"),
    ("make",),
    ("docker", "build"),
    ("docker", "compose"),
}

# CLIs whose first sub-command is part of the command's identity
# ("git rebase" and "git status" are different procedures). Derived from the
# curated tables above plus common multiplexer CLIs, so the sets stay in sync.
SUBCOMMAND_CLIS = (
    {head for (head, *rest) in HIGH_VALUE_COMMANDS if rest}
    | {head for (head, *rest) in LOW_VALUE_SUBCOMMANDS if rest}
    | {"python", "python3", "pip", "uv", "poetry", "kubectl", "gh", "ruff"}
)

# Minimum command_signal for a shell command to anchor a skill/pattern.
# Sits between "unknown multi-token" (0.7) and "unknown single token" (0.35):
# unrecognized tools must show sub-command structure to count as know-how.
MIN_COMMAND_SIGNAL = 0.5


def _command_parts(command: str) -> list[str]:
    try:
        return shlex.split(command, posix=True)
    except ValueError:
        return command.split()


def normalize_command(command: str) -> str:
    """Reduce a shell command to its pattern identity.

    "git rebase -i main" → "git rebase"; "ls -la" → "ls". Sub-commands are
    kept only for CLIs where they change the procedure (SUBCOMMAND_CLIS), so
    the analyzer and synthesizer group commands the same way command_signal
    judges them.
    """
    parts = _command_parts(command.strip())
    if not parts:
        return ""
    head = parts[0]
    if head in {"python", "python3"} and len(parts) >= 3 and parts[1] == "-m":
        return f"{head} -m {parts[2]}"
    if head in SUBCOMMAND_CLIS and len(parts) >= 2:
        return f"{head} {parts[1]}"
    return head


def command_signal(command: str) -> float:
    """Return a rough value signal for one shell command.

    0.0 means routine shell activity; 1.0 means the command likely captures a
    test/build/deploy/debugging procedure worth preserving.
    """
    parts = _command_parts(command.strip())
    if not parts:
        return 0.0
    head = parts[0]
    # "python -m pytest" is pytest, not a bare interpreter invocation —
    # judge the module instead of the trivial head.
    if head in {"python", "python3"} and len(parts) >= 3 and parts[1] == "-m":
        return command_signal(" ".join(parts[2:]))
    if head in TRIVIAL_COMMANDS:
        return 0.0
    if (head,) in HIGH_VALUE_COMMANDS:
        return 1.0
    if len(parts) >= 2:
        pair = (head, parts[1])
        if pair in LOW_VALUE_SUBCOMMANDS:
            return 0.0
        if pair in HIGH_VALUE_COMMANDS:
            return 1.0
        # Multi-token commands for non-trivial tools often encode meaningful
        # project procedure even if we do not recognize the exact subcommand.
        return 0.7
    return 0.35


def is_trivial_command(command: str) -> bool:
    return command_signal(command) == 0.0


def _tool_value(tool: str) -> float:
    if not tool:
        return 0.0
    if tool in HIGH_SIGNAL_TOOLS or tool.startswith("mcp__"):
        return 1.0
    if tool in BASIC_TOOLS:
        return 0.0
    return 0.7


def _is_nontrivial_failure(tc: Any) -> bool:
    """A failure only signals recoverable know-how if the failing call itself
    was non-trivial. A failed `ls` is navigation noise, not a recovery skill."""
    if tc.exit_code in (None, 0) and not tc.error:
        return False
    if tc.tool != "Bash":
        return True
    return command_signal(str(tc.args.get("command", ""))) > 0.0


def bundle_skill_value(bundle: EpisodeBundle) -> float:
    """Score one episode for transferable skill value."""
    tool_score = max((_tool_value(tc.tool) for tc in bundle.tool_calls), default=0.0)
    command_scores = [
        command_signal(str(tc.args.get("command", "")))
        for tc in bundle.tool_calls
        if tc.tool == "Bash" and tc.args.get("command")
    ]
    command_score = max(command_scores, default=0.0)
    recovery_score = 0.9 if any(_is_nontrivial_failure(tc) for tc in bundle.tool_calls) else 0.0
    success_bonus = 0.1 if bundle.success_signal in {"user_thanks", "tests_passed", "exit_zero"} else 0.0
    return min(1.0, max(tool_score, command_score, recovery_score) + success_bonus)


def cluster_skill_value(bundles: Iterable[EpisodeBundle]) -> float:
    values = [bundle_skill_value(b) for b in bundles]
    if not values:
        return 0.0
    return sum(values) / len(values)


def is_high_value_cluster(
    bundles: Iterable[EpisodeBundle],
    *,
    min_value: float = 0.55,
    min_nontrivial_episodes: int = 1,
) -> bool:
    materialized = list(bundles)
    if not materialized:
        return False
    nontrivial = sum(1 for b in materialized if bundle_skill_value(b) >= min_value)
    return nontrivial >= min_nontrivial_episodes and cluster_skill_value(materialized) >= min_value


# File path fragments that mark test/scratch artefacts — co-edits among these
# carry no transferable workflow signal.
SCRATCH_FILE_MARKERS = (
    "test_", "_test", "/tests/", "conftest", ".ipynb_checkpoints",
    "__pycache__", "/.git/", ".tmp", "/tmp/", "scratch",
)


def is_scratch_file(path: str) -> bool:
    p = path.lower()
    return any(m in p for m in SCRATCH_FILE_MARKERS)


def pattern_is_low_value(
    pattern_type: str,
    tool_sequence: str | None,
    metadata: dict | None = None,
) -> bool:
    """Shared triviality gate for stored Pattern rows.

    Applied by the synthesizer (before minting a skill) and the updater
    (retiring already-installed skills), so legacy DB rows created before the
    analyzer filters existed cannot resurface as skills.
    """
    meta = metadata or {}
    seq = tool_sequence or ""

    if pattern_type == "command_pattern":
        cmd = meta.get("command") or seq
        return command_signal(normalize_command(cmd)) < MIN_COMMAND_SIGNAL

    if pattern_type == "tool_sequence":
        tools = [t for t in seq.split("|") if t]
        return bool(tools) and all(t in BASIC_TOOLS for t in tools)

    if pattern_type == "error_recovery":
        tools = [t for t in seq.split("|") if t]
        error_type = meta.get("error_type", "unknown")
        return error_type == "unknown" and bool(tools) and all(t in BASIC_TOOLS for t in tools)

    if pattern_type == "file_association":
        file_a = meta.get("file_a", "")
        file_b = meta.get("file_b", "")
        if not (file_a or file_b):
            parts = seq.split("|")
            file_a = parts[0] if parts else ""
            file_b = parts[1] if len(parts) > 1 else ""
        if is_scratch_file(file_a) or is_scratch_file(file_b):
            return True
        projects = meta.get("projects") or []
        return len(set(projects)) < 2

    # preference_signal routes to memory, not skills; unknown types pass.
    return False
